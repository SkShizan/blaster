import csv
import io
import time
from datetime import datetime
from flask import make_response

# Global Log Buffer
LOG_BUFFER = []

def log(message):
    """
    Logs a message to the in-memory buffer and prints to terminal.
    Keeps only the last 1000 lines.
    """
    timestamp = datetime.now().strftime("%H:%M:%S")
    formatted_msg = f"[{timestamp}] {message}"
    print(formatted_msg)
    
    LOG_BUFFER.append(formatted_msg)
    if len(LOG_BUFFER) > 1000:
        LOG_BUFFER.pop(0)

def safe_decode(file_obj):
    """
    Attempts to decode file content using common encodings.
    """
    content_bytes = file_obj.stream.read()
    file_obj.stream.seek(0) # Reset pointer
    
    encodings = ['utf-8', 'utf-8-sig', 'latin-1', 'cp1252']
    
    for encoding in encodings:
        try:
            return content_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
            
    # Fallback to ignoring errors if all else fails
    return content_bytes.decode('utf-8', errors='ignore')

def clean_text(text):
    """Removes non-breaking spaces and strips whitespace."""
    if not text:
        return ""
    return text.replace('\xa0', ' ').replace('\u200b', '').strip()

def parse_smtp_csv(file_stream):
    """
    Parses a standard CSV with headers: Host, Port, Email, Password
    """
    smtps = []
    # robust decode
    decoded_content = safe_decode(file_stream)
    stream = io.StringIO(decoded_content, newline=None)
    
    # Use DictReader (automatically reads headers from first row)
    reader = csv.DictReader(stream)
    
    for row in reader:
        # Normalize keys to lowercase, strip spaces and invisible chars
        clean_row = {clean_text(k).lower(): clean_text(v) for k, v in row.items() if k}
        
        # We need these 3 fields minimum. Port defaults to 587 if missing.
        if 'email' in clean_row and 'password' in clean_row and 'host' in clean_row:
            try:
                smtps.append({
                    'email': clean_row['email'],
                    'password': clean_row['password'],
                    'host': clean_row['host'],
                    'port': int(clean_row.get('port', 587)) 
                })
            except ValueError:
                # Skip rows where Port is not a number
                continue
                
    return smtps

def parse_recipient_csv(file_stream):
    """
    Parses a standard CSV with header: Email
    """
    recipients = []
    decoded_content = safe_decode(file_stream)
    stream = io.StringIO(decoded_content, newline=None)
    reader = csv.DictReader(stream)
    
    for row in reader:
        clean_row = {k.strip().lower(): v.strip() for k, v in row.items() if k}
        
        if 'email' in clean_row and '@' in clean_row['email']:
            recipients.append(clean_row['email'])
            
    return recipients

def generate_remaining_report(recipients_list):
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(['Email', 'Status', 'Reason'])
    
    for r in recipients_list:
        cw.writerow([r.email, 'Not Sent', 'SMTP Limits Reached'])
        
    output = make_response(si.getvalue())
    output.headers["Content-Disposition"] = "attachment; filename=unsent_report.csv"
    output.headers["Content-type"] = "text/csv"
    return output