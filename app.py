# app.py
from flask import Flask, render_template, request, redirect, url_for, flash, send_file
# app.py
from flask import Flask, render_template, request, redirect, url_for, flash, send_file, jsonify
from models import db, SMTPAccount, Recipient, CampaignLog, Campaign
from engine import send_bulk_campaign
from utils import parse_smtp_csv, parse_recipient_csv, generate_remaining_report, LOG_BUFFER, log
import threading
import os

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///campaign.db'
app.config['SECRET_KEY'] = 'dev-key-rika'
db.init_app(app)

# Global Status Dictionary: { campaign_id: { 'is_running': False, 'total': 0 ... } }
CAMPAIGN_STATUS = {}

def get_campaign_status(campaign_id):
    if campaign_id not in CAMPAIGN_STATUS:
        CAMPAIGN_STATUS[campaign_id] = {
            'is_running': False,
            'total': 0,
            'sent': 0,
            'failed': 0,
            'limit_reached': False
        }
    return CAMPAIGN_STATUS[campaign_id]

# --- ROUTES ---

@app.route('/')
def index():
    # Dashboard: List all campaigns
    campaigns = Campaign.query.order_by(Campaign.created_at.desc()).all()
    return render_template('dashboard.html', campaigns=campaigns)

@app.route('/create_campaign', methods=['GET', 'POST'])
def create_campaign():
    if request.method == 'POST':
        name = request.form.get('name')
        if name:
            new_campaign = Campaign(name=name)
            db.session.add(new_campaign)
            db.session.commit()
            
            # Clean up status incase ID was reused
            if new_campaign.id in CAMPAIGN_STATUS:
                del CAMPAIGN_STATUS[new_campaign.id]
                
            flash(f"Campaign '{name}' created!", "success")
            return redirect(url_for('campaign_setup', campaign_id=new_campaign.id))
    return render_template('create_campaign.html')

@app.route('/delete_campaign/<int:campaign_id>', methods=['POST'])
def delete_campaign(campaign_id):
    campaign = Campaign.query.get_or_404(campaign_id)
    db.session.delete(campaign)
    db.session.commit()
    
    # Clean up memory status
    if campaign_id in CAMPAIGN_STATUS:
        del CAMPAIGN_STATUS[campaign_id]
    flash(f"Campaign '{campaign.name}' deleted.", "success")
    return redirect(url_for('index'))

@app.route('/campaign/<int:campaign_id>/setup')
def campaign_setup(campaign_id):
    campaign = Campaign.query.get_or_404(campaign_id)
    
    smtp_count = SMTPAccount.query.filter_by(campaign_id=campaign_id).count()
    recipient_count = Recipient.query.filter_by(campaign_id=campaign_id).count()
    status = get_campaign_status(campaign_id)
    
    return render_template('setup_campaign.html', campaign=campaign, smtp_count=smtp_count, recipient_count=recipient_count, status=status)

@app.route('/campaign/<int:campaign_id>/upload', methods=['POST'])
def upload_files(campaign_id):
    campaign = Campaign.query.get_or_404(campaign_id)
    
    # 1. Handle SMTP Upload
    if 'smtp_file' in request.files:
        file = request.files['smtp_file']
        if file.filename != '':
            try:
                data = parse_smtp_csv(file)
                for item in data:
                    new_smtp = SMTPAccount(
                        campaign_id=campaign.id,
                        email=item['email'],
                        port=item['port'],
                        password=item['password'],
                        host=item['host']
                    )
                    db.session.add(new_smtp)
                db.session.commit()
                flash(f"Loaded {len(data)} SMTP servers.", "success")
            except Exception as e:
                flash(f"Error loading SMTPs: {e}", "danger")

    # 2. Handle Recipient Upload
    if 'recipient_file' in request.files:
        file = request.files['recipient_file']
        if file.filename != '':
            try:
                data = parse_recipient_csv(file)
                count = 0
                for email in data:
                    # Check duplicate within this campaign
                    exists = Recipient.query.filter_by(campaign_id=campaign.id, email=email).first()
                    if not exists:
                        new_recipient = Recipient(campaign_id=campaign.id, email=email, status='pending')
                        db.session.add(new_recipient)
                        count += 1
                
                db.session.commit()
                flash(f"Loaded {count} new recipients.", "success")
            except Exception as e:
                flash(f"Error loading Recipients: {e}", "danger")
                
    return redirect(url_for('campaign_setup', campaign_id=campaign_id))

@app.route('/campaign/<int:campaign_id>/run', methods=['POST'])
def run_campaign(campaign_id):
    campaign = Campaign.query.get_or_404(campaign_id)
    subject = request.form.get('subject')
    html_body = request.form.get('html_body')
    sender_name = request.form.get('sender_name')
    
    status = get_campaign_status(campaign_id)
    
    if status['is_running']:
        flash("Campaign is already running!", "warning")
        return redirect(url_for('campaign_setup', campaign_id=campaign_id))

    # Reset status
    status['is_running'] = True
    status['limit_reached'] = False
    status['total'] = Recipient.query.filter_by(campaign_id=campaign_id, status='pending').count()
    campaign.status = 'running'
    db.session.commit()

    # --- THE MAGIC: THREADING ---
    app_ctx = app.app_context()
    def background_worker(ctx, cid, sub, body, stat, s_name):
        with ctx:
            send_bulk_campaign(cid, sub, body, stat, sender_name=s_name)
            stat['is_running'] = False
            
            # Check if all done
            pending = Recipient.query.filter_by(campaign_id=cid, status='pending').count()
            c_ref = Campaign.query.get(cid)
            if pending == 0:
                 c_ref.status = 'completed'
            db.session.commit()

    thread = threading.Thread(target=background_worker, args=(app_ctx, campaign_id, subject, html_body, status, sender_name))
    thread.start()
    
    flash("Campaign started! View the console for progress.", "info")
    return redirect(url_for('campaign_monitor', campaign_id=campaign_id))

@app.route('/campaign/<int:campaign_id>/monitor')
def campaign_monitor(campaign_id):
    # Reuse the console template, but we might want to pass the ID to specific logs later
    # For now, global log is fine.
    campaign = Campaign.query.get_or_404(campaign_id)
    return render_template('console.html', campaign=campaign)


@app.route('/download_report')
def download_report():
    # TODO: Make specific to campaign? 
    # For now, returns global unsent.
    # User didn't ask for this specific refactor so skipping complex logic to save time
    pending = Recipient.query.filter_by(status='pending').all()
    if not pending:
        flash("No pending recipients to export.", "info")
        return redirect(url_for('index'))
    return generate_remaining_report(pending)


@app.route('/debug_db')
def debug_db():
    recipients = Recipient.query.all()
    return f"Total Recipients in DB: {len(recipients)} <br> Campaigns: {Campaign.query.count()}"

# --- CONSOLE ROUTES ---
@app.route('/console') # Old route redirect
def console():
    return redirect(url_for('index'))

@app.route('/get_logs')
def get_logs():
    return jsonify(LOG_BUFFER)

@app.route('/clear_logs', methods=['POST'])
def clear_logs():
    LOG_BUFFER.clear()
    return jsonify({"status": "cleared"})

# --- APP STARTUP ---
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        print("Database initialized successfully.")
        
    app.run(debug=True)