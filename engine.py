# engine.py (Verbose Version)
import smtplib
import time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formataddr
from models import db, SMTPAccount, Recipient, CampaignLog
from datetime import date
from utils import log

def get_available_smtp(campaign_id):
    """
    Finds an SMTP account that hasn't reached its daily limit for the specific campaign.
    """
    # Get all active accounts for this campaign
    accounts = SMTPAccount.query.filter_by(campaign_id=campaign_id, status='active').order_by(SMTPAccount.id).all()
    today = date.today()
    
    for acc in accounts:
        # Check for day reset
        if acc.last_reset != today:
            log(f" [RESET] New day detected for {acc.email}. Resetting quota.")
            acc.sent_today = 0
            acc.last_reset = today
            db.session.add(acc) 
            
        # Check limit
        if acc.sent_today < acc.daily_limit:
            db.session.commit() 
            return acc
            
    db.session.commit()
    return None

def create_smtp_connection(account):
    """Establishes connection with verbose logging."""
    # CLEAN DATA ON THE FLY just in case DB has dirty data
    host = account.host.replace('\xa0', '').strip()
    email = account.email.replace('\xa0', '').strip()
    password = account.password.replace('\xa0', '').strip()
    
    log(f" [CONNECT] Attempting to connect to {host} as {email}...")
    try:
        server = smtplib.SMTP(host, account.port)
        server.starttls()
        server.login(email, password)
        
        # Reset error count on success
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

def send_bulk_campaign(campaign_id, subject, html_body, status_tracker, sender_name=None):
    log(f"--- CAMPAIGN {campaign_id} ENGINE STARTED ---")
    
    # Filter recipients by campaign_id
    recipients = Recipient.query.filter_by(campaign_id=campaign_id, status='pending').all()
    total_recipients = len(recipients)
    log(f" [INFO] Found {total_recipients} pending recipients for Campaign {campaign_id}.")
    
    current_server = None
    current_account = None

    # Use a while loop index so we can control when to advance to the next person
    idx = 0
    person_retries = 0
    MAX_RETRIES = 3  # Max times to retry a single person if SMTPs keep failing

    while idx < total_recipients:
        person = recipients[idx]
        
        # 1. Check stop signal
        if not status_tracker.get('is_running', True):
            log(" [STOP] Campaign manually stopped by user.")
            break

        # 2. Manage SMTP Rotation (Ensure we have a valid server)
        # If we don't have a server, or the current one is maxed out, get a new one.
        if not current_server or (current_account and current_account.sent_today >= current_account.daily_limit):
            
            # Close old connection if it exists
            if current_server:
                log(f" [ROTATE] Closing connection for {current_account.email}...")
                try: current_server.quit() 
                except: pass
                current_server = None

            # Get new account for this campaign
            current_account = get_available_smtp(campaign_id)
            
            if not current_account:
                log(" [CRITICAL] All SMTP limits reached or no active accounts!")
                status_tracker['limit_reached'] = True
                return "LIMIT_REACHED"
            
            # Connect
            current_server = create_smtp_connection(current_account)
            
            if not current_server:
                status_tracker['failed'] += 1
                current_account = None 
                # CRITICAL FIX: Do NOT increment 'idx'. 
                # We simply 'continue' the loop, which tries to get the next available SMTP 
                # for the SAME recipient.
                continue 

        # 3. Send the Email
        log(f" [{idx + 1}/{total_recipients}] Sending to {person.email} via {current_account.email}...")
        
        try:
            msg = MIMEMultipart()
            
            # --- CUSTOM NAME FIX ---
            if not sender_name:
                sender_name = "Lead Scraper" # Default name if none provided
            
            clean_name = sender_name.replace('\xa0', ' ').strip()
            msg['From'] = formataddr((clean_name, current_account.email))
            # -----------------------

            msg['To'] = person.email
            msg['Subject'] = subject
            
            # Anti-Spam Headers
            msg.add_header('List-Unsubscribe', f'<mailto:{current_account.email}?subject=Unsubscribe>')
            msg.add_header('Precedence', 'bulk')
            
            msg.attach(MIMEText(html_body, 'html'))

            current_server.sendmail(current_account.email, person.email, msg.as_string())

            # Success
            log(f" [OK] Sent to {person.email}.")
            current_account.sent_today += 1
            person.status = 'sent'
            
            log_entry = CampaignLog(recipient=person.email, smtp_used=current_account.email, status='success')
            db.session.add(log_entry)
            db.session.commit()
            
            status_tracker['sent'] += 1
            
            # Reset retry counter and move to NEXT person
            person_retries = 0
            idx += 1
            time.sleep(1) # Polite delay

        except Exception as e:
            # Failure handling
            log(f" [FAIL] Error sending to {person.email}: {str(e)}")
            
            # Force Reconnect (Assume SMTP is dead)
            try: current_server.quit() 
            except: pass
            current_server = None
            current_account = None
            
            # Increment Retry Count for this person
            person_retries += 1
            
            if person_retries >= MAX_RETRIES:
                log(f" [GIVE UP] Failed {MAX_RETRIES} times for {person.email}. Marking as failed.")
                person.status = 'failed'
                
                log_entry = CampaignLog(recipient=person.email, smtp_used="Multiple", status='failed', error_message=str(e))
                db.session.add(log_entry)
                db.session.commit()
                
                status_tracker['failed'] += 1
                # Give up, move to NEXT person
                person_retries = 0
                idx += 1
            else:
                log(f" [RETRY] Will retry {person.email} with a new server...")
                # Do NOT increment idx. Loop continues, finds new server, retries same person.

    if current_server:
        try: current_server.quit() 
        except: pass

    log(f"--- CAMPAIGN {campaign_id} FINISHED ---")
    return "COMPLETED"