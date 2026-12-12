"""Validate every source URL, including each redirect, before HTTP access."""

from urllib.parse import unquote, urlsplit, urlunsplit


def validate_source_url(url: str) -> str:
    if any(c.isspace() or c in '\\' for c in url):
        raise ValueError('Invalid POLYVSP URL')
    parts = urlsplit(url)
    if (parts.scheme != 'https' or parts.hostname not in {'polyvsp.ru', 'www.polyvsp.ru'}
            or parts.username is not None or parts.password is not None
            or parts.port not in {None, 443} or parts.query):
        raise ValueError('Only public HTTPS pages on polyvsp.ru are allowed (no credentials or query)')
    path = unquote(parts.path)
    if '\\' in path or any(c.isspace() for c in path) or '..' in path.split('/'):
        raise ValueError('Invalid POLYVSP path')
    if path.lower().startswith(('/wp-admin', '/wp-login', '/wp-json')):
        raise ValueError('Only public POLYVSP course pages are allowed')
    return urlunsplit(('https', parts.hostname, parts.path or '/', '', ''))
