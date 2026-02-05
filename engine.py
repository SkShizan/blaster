# engine.py (Verbose Version)
import smtplib
import time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formataddr
from models import db, SMTPAccount, Recipient, CampaignLog
from datetime import date
from utils import log

def create_smtp_connection(account):
    """Establishes connection with verbose logging."""
    host = account.host.replace('\xa0', '').strip()
    email = account.email.replace('\xa0', '').strip()
    password = account.password.replace('\xa0', '').strip()
    
    log(f" [CONNECT] Attempting to connect to {host} as {email}...")
    try:
        server = smtplib.SMTP(host, account.port, timeout=10)
        server.starttls()
        server.login(email, password)
        
        if account.error_count > 0:
            account.error_count = 0
            db.session.commit()
            
        log(f" [SUCCESS] Connected to {account.email}")
        return server

    except Exception as e:
        log(f" [ERROR] Connection Failed for {account.email}: {e}")
        account.error_count += 1
        if account.error_count >= 3:
            account.status = 'disabled'
            log(f" [DISABLE] SMTP {account.email} has been DISABLED (3 strikes).")
        db.session.commit()
        return None

def send_bulk_campaign(campaign_id, subject, html_body, status_tracker):
    # REMOVED sender_name parameter to prevent any override
    log(f"--- CAMPAIGN {campaign_id} ENGINE STARTED ---")
    
    # Refresh recipients and SMTPs to support resuming with changes
    recipients = Recipient.query.filter_by(campaign_id=campaign_id, status='pending').all()
    total_recipients = len(recipients)
    
    accounts = SMTPAccount.query.filter_by(campaign_id=campaign_id, status='active').order_by(SMTPAccount.id).all()
    
    if not accounts:
        log(" [CRITICAL] No active SMTP accounts found!")
        status_tracker['limit_reached'] = True
        return "NO_ACCOUNTS"

    log(f" [INFO] Found {total_recipients} pending recipients and {len(accounts)} SMTPs.")
    
    idx = 0
    smtp_idx = 0  # Round-robin pointer

    while idx < total_recipients:
        # Check for pause signal
        if not status_tracker.get('is_running', True):
            log(" [STOP] Campaign manually stopped or paused.")
            break

        person = recipients[idx]
        found_usable_smtp = False
        smtp_search_start = smtp_idx
        
        # 1. FIND NEXT SMTP IN ROTATION
        while True:
            current_account = accounts[smtp_idx % len(accounts)]
            
            # Daily Reset Check
            today = date.today()
            if current_account.last_reset != today:
                current_account.sent_today = 0
                current_account.last_reset = today
                db.session.commit()

            # Verify Limit
            if current_account.status == 'active' and current_account.sent_today < current_account.daily_limit:
                found_usable_smtp = True
                break
            
            # Skip this SMTP and move to next
            smtp_idx += 1
            if (smtp_idx % len(accounts)) == (smtp_search_start % len(accounts)):
                break
        
        if not found_usable_smtp:
            log(" [CRITICAL] All SMTP limits reached or accounts disabled!")
            status_tracker['limit_reached'] = True
            return "LIMIT_REACHED"

        # 2. ATTEMPT SEND
        log(f" [{idx + 1}/{total_recipients}] Sending to {person.email} via {current_account.email}...")
        
        server = create_smtp_connection(current_account)
        if not server:
            # SMTP connection failed - move pointer, retry SAME person
            smtp_idx += 1
            status_tracker['failed'] += 1
            continue

        try:
            msg = MIMEMultipart()
            
            # --- STRICT HARDCODED BRANDING ---
            # Forced to "Paypal" inside the loop so it cannot be changed on resume
            forced_name = "Paypal"
            clean_email = current_account.email.replace('\xa0', '').strip()
            
            msg['From'] = formataddr((forced_name, clean_email))
            msg['To'] = person.email.strip()
            msg['Subject'] = subject
            
            msg.add_header('List-Unsubscribe', f'<mailto:{clean_email}?subject=Unsubscribe>')
            msg.add_header('Precedence', 'bulk')
            msg.attach(MIMEText(html_body, 'html'))

            server.sendmail(clean_email, person.email.strip(), msg.as_string())
            server.quit()

            # Success
            log(f" [OK] Sent to {person.email} [Sender: {forced_name}]")
            current_account.sent_today += 1
            person.status = 'sent'
            
            log_entry = CampaignLog(recipient=person.email, smtp_used=clean_email, status='success')
            db.session.add(log_entry)
            db.session.commit()
            
            status_tracker['sent'] += 1
            
            # PROGRESS BOTH
            idx += 1
            smtp_idx += 1
            time.sleep(1) 

        except Exception as e:
            log(f" [FAIL] Error sending to {person.email}: {str(e)}")
            try: server.close()
            except: pass
            
            # Send failed - move pointer, retry SAME person with next SMTP
            smtp_idx += 1
            status_tracker['failed'] += 1

    log(f"--- CAMPAIGN {campaign_id} FINISHED ---")
    return "COMPLETED"