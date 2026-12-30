"""Wrap the plain-text email body in Tandem OS branding.

Tables and inline styles only, because Outlook ignores most other CSS.
"""
from html import escape
from pathlib import Path

LOGO = (Path(__file__).parent / "assets" / "logo.png").read_bytes()
LOGO_CID = "tandemos-logo"

PAGE = """<!DOCTYPE html>
<html lang="en"><body style="margin:0;padding:0;background:#EDEEEA">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#EDEEEA"><tr>
<td align="center" style="padding:32px 16px">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" bgcolor="#FFFFFF"
 style="width:100%;max-width:560px;border:1px solid #DCDED4;border-radius:14px">
<tr><td style="padding:28px 32px 20px;border-bottom:1px solid #DCDED4">
<table role="presentation" cellpadding="0" cellspacing="0"><tr>
<td style="padding-right:10px"><img src="cid:tandemos-logo" width="18" height="26" alt=""
 style="display:block"></td>
<td style="font:600 21px Archivo,'Segoe UI',Arial,sans-serif;letter-spacing:-0.03em;color:#0C1B23">\
Tandem <span style="font-weight:400;color:#69787C">OS</span></td>
</tr></table></td></tr>
<tr><td style="padding:24px 32px 14px;font:15px/1.6 Archivo,'Segoe UI',Arial,sans-serif;\
color:#0C1B23">
{body}
</td></tr></table></td></tr></table></body></html>
"""


def wrap(text: str) -> str:
    paragraphs = [p for p in text.strip().split("\n\n") if p.strip()]
    return PAGE.replace("{body}", "\n".join(
        '<p style="margin:0 0 16px">' + escape(p.strip()).replace("\n", "<br>") + "</p>"
        for p in paragraphs))
