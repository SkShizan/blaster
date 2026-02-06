# models.py
from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
import uuid

db = SQLAlchemy()

class Campaign(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(20), default='draft') # draft, running, completed
    
    # Relationships
    smtps = db.relationship('SMTPAccount', backref='campaign', lazy=True, cascade="all, delete-orphan")
    recipients = db.relationship('Recipient', backref='campaign', lazy=True, cascade="all, delete-orphan")

class SMTPAccount(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    campaign_id = db.Column(db.Integer, db.ForeignKey('campaign.id'), nullable=False)
    
    host = db.Column(db.String(100))
    port = db.Column(db.Integer)
    email = db.Column(db.String(100))
    password = db.Column(db.String(100))
    
    # Quota Management
    daily_limit = db.Column(db.Integer, default=100)
    sent_today = db.Column(db.Integer, default=0)
    last_reset = db.Column(db.Date, default=datetime.utcnow().date)
    
    # Health Management
    status = db.Column(db.String(20), default='active') 
    error_count = db.Column(db.Integer, default=0) 

class Recipient(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    campaign_id = db.Column(db.Integer, db.ForeignKey('campaign.id'), nullable=False)
    
    email = db.Column(db.String(100))
    status = db.Column(db.String(20), default='pending') 

    tracking_id = db.Column(db.String(36), default=lambda: str(uuid.uuid4()), unique=True)
    
    is_opened = db.Column(db.Boolean, default=False)
    opened_at = db.Column(db.DateTime, nullable=True)
    
    is_clicked = db.Column(db.Boolean, default=False)
    clicked_at = db.Column(db.DateTime, nullable=True)
    open_confidence = db.Column(db.String(300))
    
class CampaignLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    # Optional: Link log to campaign too if needed, but for now simple logging is okay
    recipient = db.Column(db.String(100))
    smtp_used = db.Column(db.String(100))
    status = db.Column(db.String(20)) 
    error_message = db.Column(db.String(200))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)