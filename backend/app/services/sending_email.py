import smtplib
from email.mime.application import MIMEApplication
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import os
from dotenv import load_dotenv
import logging

logging.basicConfig(level=logging.WARNING)

def recipients_from_env(name: str) -> list[str]:
    """Comma-separated addresses from an env var; empty means "send to the sender"."""
    load_dotenv()
    return [address.strip() for address in os.environ.get(name, '').split(',') if address.strip()]


class EmailSender:
    def __init__(self, receivers: list[str] | None = None):
        load_dotenv()

        self.sender = os.environ.get('EMAIL')
        self.password = os.environ.get('EMAIL_PASSWORD')
        self.receiver = list(receivers) if receivers else [self.sender]
        
        host = os.environ.get('SMTP_HOST', 'mail.itnetwork.co.th')
        port = int(os.environ.get('SMTP_PORT', '25'))
        # Without a timeout a blocked SMTP port hangs the job forever.
        timeout = float(os.environ.get('SMTP_TIMEOUT', '60'))
        self.smtp = smtplib.SMTP(host, port, timeout=timeout)
        # SMTP debug output includes the AUTH exchange; never enable it outside local debugging.
        self.smtp.set_debuglevel(0)
        self.smtp.starttls()
        self.smtp.login(self.sender, self.password)
        
    def send_email(self, subject, body, html_body=None, attachments=None):
        """attachments: optional list of (filename, bytes)."""
        if html_body is None:
            text = MIMEText(body, 'plain', 'utf-8')
        else:
            text = MIMEMultipart('alternative')
            text.attach(MIMEText(body, 'plain', 'utf-8'))
            text.attach(MIMEText(html_body, 'html', 'utf-8'))
        if attachments:
            msg = MIMEMultipart('mixed')
            msg.attach(text)
            for filename, content in attachments:
                subtype = 'pdf' if filename.lower().endswith('.pdf') else 'octet-stream'
                part = MIMEApplication(content, _subtype=subtype)
                part.add_header('Content-Disposition', 'attachment', filename=filename)
                msg.attach(part)
        else:
            msg = text
        msg['Subject'] = subject
        msg['From'] = self.sender
        msg['To'] = ', '.join(self.receiver)

        self.smtp.sendmail(self.sender, self.receiver, msg.as_string())
        try:
            self.smtp.quit()
        except (OSError, smtplib.SMTPException) as exc:
            # The message was accepted; a QUIT failure must not trigger a resend.
            logging.warning("SMTP quit failed after delivery: error_type=%s", type(exc).__name__)
            try:
                self.smtp.close()
            except OSError as close_exc:
                logging.warning("SMTP close failed: error_type=%s", type(close_exc).__name__)