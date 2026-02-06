# app.py
from flask import Flask, render_template, request, redirect, url_for, flash, send_file, jsonify
from models import db, SMTPAccount, Recipient, CampaignLog, Campaign
from engine import send_bulk_campaign
from utils import parse_smtp_csv, parse_recipient_csv, generate_remaining_report, LOG_BUFFER, log
import threading
import os
import requests
from datetime import datetime

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///campaign.db'
app.config['SECRET_KEY'] = 'dev-key-rika'
db.init_app(app)

# --- WAL MODE (HIGH SPEED SQLITE) ---
from sqlalchemy import event
with app.app_context():
    if 'sqlite' in app.config['SQLALCHEMY_DATABASE_URI']:
        try:
            # Enable Write-Ahead Logging (WAL) for concurrency
            db.session.execute(db.text("PRAGMA journal_mode=WAL;"))
            db.session.execute(db.text("PRAGMA synchronous=NORMAL;"))
            db.session.commit()
            print(" [SYSTEM] SQLite WAL Mode Enabled (High Speed)")
        except Exception as e:
            print(f" [WARNING] Could not enable WAL mode: {e}")
# ------------------------------------

# Global Status Dictionary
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

# --- DASHBOARD ROUTES ---

@app.route('/')
def index():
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
    
    if campaign_id in CAMPAIGN_STATUS:
        del CAMPAIGN_STATUS[campaign_id]
    flash(f"Campaign '{campaign.name}' deleted.", "success")
    return redirect(url_for('index'))

# --- SETUP & ASSET ROUTES ---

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
    
    if 'smtp_file' in request.files:
        file = request.files['smtp_file']
        if file.filename != '':
            try:
                data = parse_smtp_csv(file)
                for item in data:
                    new_smtp = SMTPAccount(
                        campaign_id=campaign.id, email=item['email'],
                        port=item['port'], password=item['password'], host=item['host']
                    )
                    db.session.add(new_smtp)
                db.session.commit()
                flash(f"Loaded {len(data)} SMTP servers.", "success")
            except Exception as e:
                flash(f"Error loading SMTPs: {e}", "danger")

    if 'recipient_file' in request.files:
        file = request.files['recipient_file']
        if file.filename != '':
            try:
                data = parse_recipient_csv(file)
                count = 0
                for email in data:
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

# --- CONTROL ROUTES (RUN / PAUSE) ---

@app.route('/campaign/<int:campaign_id>/pause', methods=['POST'])
def pause_campaign(campaign_id):
    status = get_campaign_status(campaign_id)
    status['is_running'] = False
    
    campaign = Campaign.query.get_or_404(campaign_id)
    campaign.status = 'paused'
    db.session.commit()
    
    flash("Campaign paused.", "info")
    return redirect(url_for('campaign_setup', campaign_id=campaign_id))

@app.route('/campaign/<int:campaign_id>/run', methods=['POST'])
def run_campaign(campaign_id):
    campaign = Campaign.query.get_or_404(campaign_id)
    
    subject = request.form.get('subject')
    html_body = request.form.get('html_body')
    
    status = get_campaign_status(campaign_id)
    if status['is_running']:
        flash("Campaign is already running!", "warning")
        return redirect(url_for('campaign_setup', campaign_id=campaign_id))

    status['is_running'] = True
    status['limit_reached'] = False
    status['total'] = Recipient.query.filter_by(campaign_id=campaign_id, status='pending').count()
    campaign.status = 'running'
    db.session.commit()

    app_ctx = app.app_context()
    
    def background_worker(ctx, cid, sub, body, stat):
        with ctx:
            send_bulk_campaign(cid, sub, body, stat)
            stat['is_running'] = False
            
            pending = Recipient.query.filter_by(campaign_id=cid, status='pending').count()
            c_ref = Campaign.query.get(cid)
            if pending == 0:
                 c_ref.status = 'completed'
            db.session.commit()

    thread = threading.Thread(target=background_worker, args=(app_ctx, campaign_id, subject, html_body, status))
    thread.start()
    
    flash("Campaign started/resumed!", "info")
    return redirect(url_for('campaign_monitor', campaign_id=campaign_id))

# --- MONITORING & UTILS ---

@app.route('/campaign/<int:campaign_id>/monitor')
def campaign_monitor(campaign_id):
    campaign = Campaign.query.get_or_404(campaign_id)
    return render_template('console.html', campaign=campaign)

@app.route('/download_report')
def download_report():
    pending = Recipient.query.filter_by(status='pending').all()
    if not pending:
        flash("No pending recipients to export.", "info")
        return redirect(url_for('index'))
    return generate_remaining_report(pending)

@app.route('/get_logs')
def get_logs():
    return jsonify(LOG_BUFFER)

@app.route('/clear_logs', methods=['POST'])
def clear_logs():
    LOG_BUFFER.clear()
    return jsonify({"status": "cleared"})

# --- NEW: SYNC STATS ROUTE (UPDATED FOR ENTERPRISE TRACKING) ---
TRACKING_API_URL = "https://pyscrapper.pythonanywhere.com/api/get_stats"

@app.route('/campaign/<int:campaign_id>/sync_stats')
def sync_stats(campaign_id):
    try:
        # 1. Fetch data from PythonAnywhere
        response = requests.get(TRACKING_API_URL, timeout=10)
        
        if response.status_code == 200:
            data = response.json()
            
            # Use Dictionaries now (Key: UUID, Value: Confidence String / User Agent)
            opens_dict = data.get('opens', {})  
            clicks_dict = data.get('clicks', {})
            
            updated_count = 0
            
            # 2. Update DB: Find recipients for this campaign
            recipients = Recipient.query.filter_by(campaign_id=campaign_id).all()
            
            for r in recipients:
                # --- CHECK OPENS ---
                if r.tracking_id in opens_dict:
                    # Always capture the latest confidence score (e.g. "HIGH (Human)")
                    # This allows "upgrading" a Bot view to a Human view if they open it later.
                    raw_score = opens_dict[r.tracking_id]
                    r.open_confidence = raw_score
                    
                    if not r.is_opened:
                        r.is_opened = True
                        r.opened_at = datetime.utcnow()
                        updated_count += 1
                
                # --- CHECK CLICKS ---
                if r.tracking_id in clicks_dict:
                    if not r.is_clicked:
                        r.is_clicked = True
                        r.clicked_at = datetime.utcnow()
                        updated_count += 1
                    
                    # A click implies a 100% Human Open
                    if not r.is_opened:
                        r.is_opened = True
                        r.opened_at = datetime.utcnow()
                        r.open_confidence = "HIGH (Human) - Click Verified" 
            
            db.session.commit()
            flash(f"Sync Complete! Updated {updated_count} records.", "success")
        else:
            flash("Could not connect to Tracking Server (Status != 200).", "warning")

    except Exception as e:
        flash(f"Sync Error: {str(e)}", "danger")

    return redirect(url_for('campaign_monitor', campaign_id=campaign_id))

if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    
    # --- AUTO-OPEN BROWSER ---
    import webbrowser
    from threading import Timer

    def open_browser():
        webbrowser.open_new("http://127.0.0.1:5000")

    Timer(1, open_browser).start()
    
    # Debug=False for production/EXE
    app.run(debug=False)