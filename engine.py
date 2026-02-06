import smtplib
import time
import threading
import re  # <--- NEW IMPORT for Link Rewriting
from urllib.parse import quote  # <--- NEW IMPORT for URL Encoding
from concurrent.futures import ThreadPoolExecutor
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formataddr
from models import db, SMTPAccount, Recipient, CampaignLog
from datetime import date
from utils import log
from flask import current_app

# --- CONFIGURATION ---
MAX_WORKERS = 20  # Runs 20 emails in parallel (Adjust up to 50 if needed)
DB_LOCK = threading.Lock() # Prevents database crashes during high-speed sending

# --- TRACKING CONFIGURATION ---
# This points to your cloud tracker on PythonAnywhere
TRACKING_DOMAIN = "https://pyscrapper.pythonanywhere.com"

def rewrite_links(html_body, tracking_id):
    """
    Finds all links in the HTML and wraps them with the tracking redirect.
    Example: <a href="http://google.com"> -> <a href=".../click/UID?target=http://google.com">
    """
    def replace_match(match):
        original_url = match.group(1)
        safe_url = quote(original_url) # Encodes spaces and special chars (e.g. + becomes %2B)
        return f'href="{TRACKING_DOMAIN}/click/{tracking_id}?target={safe_url}"'

    # --- UPDATED REGEX ---
    # Matches: href="https://...", href="http://...", OR href="tel:..."
    return re.sub(r'href=["\']((?:https?://|tel:)[^"\']+)["\']', replace_match, html_body, flags=re.IGNORECASE)

def create_smtp_connection(account):
    """Establishes connection."""
    host = account.host.replace('\xa0', '').strip()
    email = account.email.replace('\xa0', '').strip()
    password = account.password.replace('\xa0', '').strip()
    
    try:
        # Lower timeout for speed
        server = smtplib.SMTP(host, account.port, timeout=10)
        server.starttls()
        server.login(email, password)
        return server
    except Exception as e:
        with DB_LOCK:
            log(f" [ERROR] Connection Failed for {email}: {e}")
        return None

def send_single_email(app_context, campaign_id, person_email, subject, html_body, account_data, status_tracker):
    """
    Worker function to send a SINGLE email. 
    Running inside a thread, so it needs its own app context and DB lock.
    """
    host = account_data['host']
    user = account_data['email']
    password = account_data['password']
    port = account_data['port']
    
    # --- SENDGRID CONFIGURATION (CHANGE THESE IF NEEDED) ---
    forced_name = "Paypal"  # <--- REPLACE WITH YOUR NAME
    verified_sender = "contact@yourdomain.com" # <--- REPLACE WITH YOUR VERIFIED SENDGRID EMAIL
    
    # Logic: If using SendGrid/API Key, use the verified sender. Otherwise, use the login email.
    if "apikey" in user or "sendgrid" in host:
        from_addr = formataddr((forced_name, verified_sender))
    else:
        from_addr = formataddr((forced_name, user))

    try:
        # --- NEW: FETCH TRACKING ID & PREPARE CONTENT ---
        tracking_id = "unknown"
        
        # We need to query the DB safely within the lock/context to get the UUID
        with DB_LOCK:
            with app_context:
                recip = Recipient.query.filter_by(campaign_id=campaign_id, email=person_email).first()
                if recip:
                    tracking_id = recip.tracking_id

        # 1. Rewrite Links for Click Tracking
        final_html = rewrite_links(html_body, tracking_id)

        # 2. Add Open Tracking Pixel (UPDATED FOR SPEED TRAP & RETINA)
        # --- NEW CHANGES START HERE ---
        sent_timestamp = int(time.time()) # Capture current time for Speed Trap
        base_url = f"{TRACKING_DOMAIN}/track/{tracking_id}?t={sent_timestamp}"
        
        # Use srcset for Retina detection + standard src
        tracking_pixel = f'<img src="{base_url}&type=std" srcset="{base_url}&type=retina 2x" width="1" height="1" border="0" alt="" />'
        # --- NEW CHANGES END HERE ---
        
        if "</body>" in final_html:
            final_html = final_html.replace("</body>", f"{tracking_pixel}</body>")
        else:
            final_html += tracking_pixel
        # ------------------------------------------------

        # 3. Connect (New connection per thread)
        server = smtplib.SMTP(host, port, timeout=10)
        server.starttls()
        server.login(user, password)
        
        # 4. Prepare Message
        msg = MIMEMultipart()
        msg['From'] = from_addr
        msg['To'] = person_email
        msg['Subject'] = subject
        msg.add_header('List-Unsubscribe', f'<mailto:{verified_sender}?subject=Unsubscribe>')
        msg.add_header('Precedence', 'bulk')
        
        # ATTACH THE MODIFIED HTML (WITH PIXEL & LINKS)
        msg.attach(MIMEText(final_html, 'html')) 
        
        # 5. Send
        server.sendmail(user, person_email, msg.as_string())
        server.quit()

        # 6. Success - Update DB safely
        with DB_LOCK:
            with app_context:
                status_tracker['sent'] += 1
                log(f" [OK] Sent to {person_email}")
                
                # Log to DB
                log_entry = CampaignLog(recipient=person_email, smtp_used=user, status='success')
                db.session.add(log_entry)
                
                # Mark recipient as sent
                recip = Recipient.query.filter_by(campaign_id=campaign_id, email=person_email).first()
                if recip:
                    recip.status = 'sent'
                
                db.session.commit()

    except Exception as e:
        with DB_LOCK:
            status_tracker['failed'] += 1
            log(f" [FAIL] Error sending to {person_email}: {str(e)}")

def send_bulk_campaign(campaign_id, subject, html_body, status_tracker):
    log(f"--- CAMPAIGN {campaign_id} HIGH-SPEED ENGINE STARTED ---")
    
    # 1. Fetch Resources
    recipients = Recipient.query.filter_by(campaign_id=campaign_id, status='pending').all()
    # Convert recipients to list of strings to avoid DB detachment issues in threads
    recipient_emails = [r.email for r in recipients]
    
    smtp_accounts = SMTPAccount.query.filter_by(campaign_id=campaign_id, status='active').all()
    
    if not smtp_accounts:
        log(" [CRITICAL] No active SMTP accounts found!")
        status_tracker['limit_reached'] = True
        return "NO_ACCOUNTS"
    
    # Convert SMTPs to dictionaries for thread safety
    smtp_list = []
    for acc in smtp_accounts:
        smtp_list.append({
            'host': acc.host,
            'port': acc.port,
            'email': acc.email,
            'password': acc.password
        })

    total = len(recipient_emails)
    log(f" [INFO] Targeting {total} recipients with {MAX_WORKERS} threads.")

    # 2. Capture App Context (Crucial for Flask-SQLAlchemy in threads)
    app = current_app._get_current_object()
    app_ctx = app.app_context()

    # 3. Start Thread Pool
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        smtp_cycle = 0 # Round robin index
        
        for email in recipient_emails:
            # Check stop signal (Checked before submitting each task)
            if not status_tracker.get('is_running', True):
                log(" [STOP] Campaign Paused.")
                break
                
            # Pick SMTP Account (Round Robin)
            current_smtp = smtp_list[smtp_cycle % len(smtp_list)]
            smtp_cycle += 1
            
            # Submit task to worker pool
            executor.submit(
                send_single_email, 
                app_ctx, 
                campaign_id, 
                email, 
                subject, 
                html_body, 
                current_smtp, 
                status_tracker
            )

    log(f"--- CAMPAIGN {campaign_id} FINISHED ---")
    return "COMPLETED"