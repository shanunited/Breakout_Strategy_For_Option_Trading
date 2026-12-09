"""Keep secrets, request URLs and broker response bodies out of application logs."""
import os
import re


def safe_error(exc, token=''):
    message = str(exc)
    for secret in (token, os.getenv('UPSTOX_ACCESS_TOKEN', '')):
        if secret:
            message = message.replace(secret, '[REDACTED]')
    message = re.sub(r'https?://\S+|wss?://\S+', '[request URL]', message)
    message = re.sub(r'(?i)Bearer\s+\S+', 'Bearer [REDACTED]', message)
    message = re.sub(r'eyJ[A-Za-z0-9_.-]+', '[REDACTED]', message)
    return f'{type(exc).__name__}: {message[:500]}'
