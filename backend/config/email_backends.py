"""Email backend that sends via Resend's HTTP API instead of SMTP.

PythonAnywhere's free tier blocks outbound SMTP entirely, but allows HTTPS to a
small allowlist that includes api.resend.com — so mail has to go out over HTTP
instead. Every current call site in this project uses plain send_mail()/
EmailMessage (see config/views.py, billing/management/commands/send_admin_digest.py,
audit/management/commands/backup_database.py) — no HTML alternatives, no cc,
no reply-to — but html/cc/reply_to are supported below anyway since Django's
EmailMessage always exposes them.
"""
import base64
from email.mime.base import MIMEBase

import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

RESEND_API_URL = 'https://api.resend.com/emails'


class ResendEmailBackend(BaseEmailBackend):
    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently)
        self.api_key = settings.RESEND_API_KEY

    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        sent = 0
        for message in email_messages:
            try:
                self._send(message)
                sent += 1
            except Exception:
                if not self.fail_silently:
                    raise
        return sent

    def _send(self, message):
        payload = {
            'from': message.from_email,
            'subject': message.subject,
            'text': message.body,
        }

        for content, mimetype in getattr(message, 'alternatives', None) or []:
            if mimetype == 'text/html':
                payload['html'] = content
                break

        if message.reply_to:
            payload['reply_to'] = list(message.reply_to)

        attachments = [self._encode_attachment(a) for a in message.attachments]
        if attachments:
            payload['attachments'] = attachments

        to = list(message.to)
        cc = list(message.cc)
        bcc = list(message.bcc)

        if to:
            if cc:
                payload['cc'] = cc
            if bcc:
                payload['bcc'] = bcc
            self._post({**payload, 'to': to})
        else:
            # No visible recipient (e.g. an admin broadcast sent with bcc-only,
            # to=[]) — Resend always requires `to`, and it's always a visible
            # header, so a single call with everyone in `bcc` would defeat the
            # point of using bcc in the first place. Send one request per
            # recipient instead, each as the sole `to`.
            for recipient in cc + bcc:
                self._post({**payload, 'to': [recipient]})

    def _post(self, payload):
        response = requests.post(
            RESEND_API_URL,
            headers={
                'Authorization': f'Bearer {self.api_key}',
                'Content-Type': 'application/json',
            },
            json=payload,
            timeout=10,
        )
        if response.status_code >= 400:
            raise RuntimeError(f'Resend API error {response.status_code}: {response.text}')

    def _encode_attachment(self, attachment):
        if isinstance(attachment, MIMEBase):
            filename = attachment.get_filename() or 'attachment'
            content = attachment.get_payload(decode=True)
        else:
            filename, content, _mimetype = attachment
        if isinstance(content, str):
            content = content.encode('utf-8')
        return {'filename': filename, 'content': base64.b64encode(content).decode('ascii')}
