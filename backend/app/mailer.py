"""Best-effort SMTP/SendGrid email for case + follow-up notifications."""
import os
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

HOST = os.getenv("SMTP_HOST", "smtp.sendgrid.net")
PORT = int(os.getenv("SMTP_PORT", "587"))
USER = os.getenv("SMTP_USER", "apikey")
KEY = os.getenv("SENDGRID_API_KEY") or os.getenv("SMTP_PASSWORD")
TO = [s.strip() for s in os.getenv("SUPPORT_TO", "support@liquidtech.co.tz").split(",") if s.strip()]
CC = [s.strip() for s in os.getenv("SUPPORT_CC", "").split(",") if s.strip()]
FROM = os.getenv("SUPPORT_FROM", "msaada-bot@liquidtech.co.tz")
FROM_NAME = os.getenv("SUPPORT_FROM_NAME", "Msaada")


def send_ticket_email(ticket: dict):
    if not KEY or not TO:
        return {"sent": False, "reason": "not configured"}
    sev = (ticket.get("severity") or "medium").upper()
    subject = f"[Msaada] {ticket.get('reference') or ticket.get('id', '')} {ticket.get('customerName', '')} — {sev} ({ticket.get('assignedGroup', '')})"
    body = (
        f"Case reference: {ticket.get('reference') or ticket.get('id')}\n"
        f"Opco:           {ticket.get('opco', '')}\n"
        f"Assigned group: {ticket.get('assignedGroup', '')}\n"
        f"Status:         {ticket.get('status', 'New')}\n"
        f"Severity:       {sev}\n\n"
        f"CUSTOMER\n  Name:      {ticket.get('customerName', '(n/a)')}\n"
        f"  CID:       {ticket.get('cid', '')}\n  Interface: {ticket.get('interface', '')}\n"
        f"  Contact:   {ticket.get('contact', '')}\n\nSUMMARY\n{ticket.get('summary', '')}\n"
    )
    if ticket.get("preEscalationChecks"):
        body += f"\nALREADY CHECKED\n{ticket['preEscalationChecks']}\n"
    msg = MIMEMultipart("alternative")
    msg["From"] = f"{FROM_NAME} <{FROM}>"
    msg["To"] = ", ".join(TO)
    if CC:
        msg["Cc"] = ", ".join(CC)
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))
    try:
        with smtplib.SMTP(HOST, PORT, timeout=15) as s:
            s.starttls()
            s.login(USER, KEY)
            s.sendmail(FROM, TO + CC, msg.as_string())
        return {"sent": True}
    except Exception as e:
        return {"sent": False, "reason": str(e)}