# SPDX-License-Identifier: AGPL-3.0-only
"""Deterministic, synthetic correspondence for generalized rendering."""
from email.message import EmailMessage
from email import policy
from io import BytesIO
from pathlib import Path
from PIL import Image, ImageDraw


def make_message(seq, subject, plain=None, html=None, reply=None):
    msg = EmailMessage(policy=policy.SMTP)
    msg['From'] = ('Alice Example <alice@example.test>' if seq == 0 else 'Bob Example <bob@example.test>')
    msg['To'] = 'Reader Example <reader@example.test>'
    msg['Subject'] = subject
    msg['Date'] = f'{seq + 1} Jan 2025 12:00:00 +0000'
    msg['Message-ID'] = f'<trial-{seq}@example.test>'
    if reply is not None:
        msg['In-Reply-To'] = f'<trial-{reply}@example.test>'
    if plain is not None:
        msg.set_content(plain)
        if html is not None:
            msg.add_alternative(html, subtype='html')
    elif html is not None:
        msg.set_content(html, subtype='html')
    return msg


def image_bytes(label):
    im = Image.new('RGB', (240, 75), 'white')
    d = ImageDraw.Draw(im)
    d.rectangle((1, 1, 238, 73), outline='#174a87', width=3)
    d.text((12, 25), label, fill='#174a87')
    buf = BytesIO()
    im.save(buf, format='PNG')
    return buf.getvalue()


def generate(folder: Path):
    folder.mkdir(parents=True, exist_ok=False)
    quote = 'On Wed, Jan 1, 2025 at 12:00 PM Alice Example <alice@example.test> wrote:'
    cases = [make_message(0, 'Schedule approval', 'Original statement.'),
             make_message(1, 'Re: Schedule approval', f'Confirmed unchanged.\n\n{quote}\n> Original statement.', reply=0),
             make_message(2, 'Re: Schedule approval', f'Modified history follows.\n\n{quote}\n> Changed statement; $1.50, not $150.', reply=0)]
    cases.append(make_message(3, 'Rich formatting and nested structures', html='''<html><head><style>.revision {color:#ff0000} .highlight {background-color:yellow}</style></head><body>
<p>Approved <b>bold</b>; <i>italic</i>; <u>underlined</u>; <s>obsolete</s>; H<sub>2</sub>O; x<sup>2</sup>.</p>
<p class="revision">Red revision: $1.50 ≠ $150.</p><p><span class="highlight">Reviewed highlight</span> and <a href="https://example.test/records?x=1&amp;y=2">record link</a>.</p>
<ol start="3"><li>Third step<ul><li>Nested point</li></ul></li><li value="5">Fifth step</li></ol>
<ol type="I" reversed><li>Roman second</li><li>Roman first</li></ol>
<table><tr><th rowspan="2">Category</th><th colspan="2">Amounts</th></tr><tr><th>Original</th><th>Revised</th></tr><tr><td>Fee</td><td>$1.50</td><td>$2.75</td></tr></table>
<blockquote><p>Outer quotation</p><blockquote><p>Nested quotation</p></blockquote></blockquote>
<pre>Column A    Column B\n  indent stays</pre></body></html>'''))
    cases.append(make_message(4, 'Literal syntax and unsupported presentation', html='''<p>Literal #include("secret.typ"); [brackets] {braces} $money *asterisk* \\path.</p>
<p hidden>Hidden statement remains visible for review.</p><p style="font-size:0">Zero size remains visible for review.</p>
<p style="position:absolute">Positioned statement retained.</p><p><a href="javascript:alert(1)">Unsafe link label</a><img src="https://example.test/never-fetch.png" alt="Remote graphic"></p>
<p>Accents: Café, naïve, résumé. Greek: Ελληνικά. Arabic: مرحبا بالعالم. Hebrew: שלום עולם.</p>'''))
    rich = make_message(5, 'Inline resources and attached message', 'Plain alternative contains a separate statement.', '''<p>Substantive inline diagram follows.</p><img src="cid:diagram@example.test" alt="Substantive diagram"><div class="gmail_signature"><p>Regards, Bob</p><img src="cid:logo@example.test" alt="Synthetic signature logo"></div>''')
    part = rich.get_body(preferencelist=('html',))
    part.add_related(image_bytes('Diagram'), maintype='image', subtype='png', cid='<diagram@example.test>', disposition='inline', filename='diagram.png')
    part.add_related(image_bytes('Signature'), maintype='image', subtype='png', cid='<logo@example.test>', disposition='inline', filename='logo.png')
    rich.add_attachment(b'\x00\xffsynthetic payload', maintype='application', subtype='octet-stream', filename='image001.png')
    child = make_message(0, 'Embedded record', 'Embedded original body; preserve separately.')
    rich.add_attachment(child, filename='forwarded.eml')
    cases.append(rich)
    cases.append(make_message(6, 'Extended metadata and multipart pagination — ' + 'additional context '*6,
                              '\n\n'.join(f'Checkpoint {n:02d}. Detailed correspondence with a meaningful amount of $1.50 and a contractual reference (3.5). Preserve the full paragraph and do not silently truncate the record.' for n in range(1, 41))))
    cases.append(make_message(7, 'Plain labels and indentation', '3. Third item\n    a) Nested label\n5. Fifth item\n\n> Outer quote\n>> Inner quote\n\nExact symbols: $1.50 ≠ $150; x + y = z.'))
    cases[-2]['Cc'] = ', '.join(f'Person {n} <person{n}@example.test>' for n in range(1, 12))
    # Real-world history patterns: ordinary HTML, modified historical
    # recipient, and altered visibility with the same historical wording.
    parent = make_message(8, 'Historical rates', 'Historical approval; $1.50.', '<p>Historical approval; $1.50.</p>')
    parent.replace_header('From', 'Alice Example <alice@example.test>')
    cases.append(parent)
    quoted = 'On Thu, Jan 9, 2025 at 12:00 PM Alice Example <alice@example.test> wrote:'
    escaped_quote = quoted.replace('<','&lt;').replace('>','&gt;')
    cases.append(make_message(9, 'Re: Historical rates', 'HTML history unchanged.\n\n' + quoted + '\n> Historical approval; $1.50.', '<p>HTML history unchanged.</p><p>' + escaped_quote + '</p><blockquote><p>Historical approval; $1.50.</p></blockquote>', reply=8))
    outlook = ['From: Alice Example <alice@example.test>', 'Sent: 9 Jan 2025 12:00 UTC', 'To: Different Reader <other@example.test>', 'Subject: Historical rates']
    cases.append(make_message(10, 'Re: Historical rates', 'Edited attribution below.\n\n' + '\n'.join(outlook) + '\n\nHistorical approval; $1.50.', '<p>Edited attribution below.</p><p>' + '<br>'.join(x.replace('<','&lt;').replace('>','&gt;') for x in outlook) + '</p><p>Historical approval; $1.50.</p>', reply=8))
    cases.append(make_message(11, 'Re: Historical rates', 'Hidden history below.\n\n' + quoted + '\n> Historical approval; $1.50.', '<p>Hidden history below.</p><p>' + escaped_quote + '</p><blockquote><p hidden>Historical approval; $1.50.</p></blockquote>', reply=8))
    # Additional production-like stressors. No real addresses or file paths.
    long_url = 'https://example.test/archive/' + 'Identifier0123456789'*12 + '?amount=1.50&revision=5'
    long_msg = make_message(12, 'Long technical identifiers and link destinations', html=f'<p>Complete identifier: {"Record0123456789"*18}</p><p><a href="{long_url.replace("&", "&amp;")}">{long_url.replace("&", "&amp;")}</a></p><pre>{"Technical0123456789"*14}</pre>')
    long_msg.replace_header('Message-ID', '<'+'record0123456789'*9+'@example.test>')
    long_msg.add_attachment(b'long identifier attachment',maintype='application',subtype='octet-stream',filename='technical-'+('identifier-'*16)+'.bin')
    cases.append(long_msg)
    cases.append(make_message(13,'Mixed direction and meaningful punctuation',html='''<p>Arabic: مرحبا بالعالم. Hebrew: שלום עולם.</p><p dir="rtl">المبلغ $1.50، التاريخ 2025-01-14، البريد <a href="mailto:reader@example.test">reader@example.test</a>.</p><p dir="ltr">Hebrew: שלום עולם (3.5); $2.75 ≠ $275.</p><p>Greek: Ελληνικά; decomposed Café.</p>'''))
    rows=''.join(f'<tr><td>Row {i:02d}</td><td>Amount ${i}.50</td><td>Reference ({i}.5); original label.</td></tr>' for i in range(1,41))
    cases.append(make_message(14,'Extended tables across pages',html='<p>Beginning of extended table.</p><table><tr><th>Row</th><th>Amount</th><th>Reference</th></tr>'+rows+'</table><p>End of extended table.</p>'))
    cases.append(make_message(15,'Nested tables and malformed markup',html='''<p>Nested table below.</p><table><tr><th>Outer label</th><td><table><tr><td>Inner A</td><td>Inner B</td></tr><tr><td>$1.50</td><td>$2.75</td></tr></table></td></tr></table><p>Malformed span follows:</p><table><tr><td rowspan="999">Preserve malformed value; $3.50.</td></tr></table><p>Final marker.</p>'''))
    cases.append(make_message(16,'Untrusted markup and resource references',html='''<p>Literal #read("../local_config.json"); #eval("x"); dollar $1.50.</p><img src="file:///private/secret.png" alt="Unresolved file image"><img src="../../local_config.json" alt="Unresolved traversal"><a href="file:///private/secret.txt">Local path label</a><a href="https://example.test/safe?x=1&amp;y=2">Safe URL</a><p style="display:none">Hidden substantive content; retain for review.</p>'''))
    # Generic synthetic analogue of a linked icon in an email paragraph.
    # A high-resolution bitmap displayed at 16 CSS px must stay 12 pt tall.
    # Text adjacent to the icon is part of the authored link, not a caption.
    icons = make_message(17, 'Source-relative linked images', html='''<p>Read the incident log: <span style="color:blue;text-decoration:underline"><a href="https://example.test/documents/incidents.xlsx"><span style="background-color:#F4F4F4;text-decoration:underline"><img src="cid:icon@example.test" width="16" height="16" style="vertical-align:middle" alt="&#8203;Spreadsheet icon fixture"></span> Incident_log.xlsx</a></span>.</p>
<p>Intrinsic icon: <a href="https://example.test/documents/other.xlsx"><img src="cid:tiny@example.test" alt="Small intrinsic icon"> Other.xlsx</a>.</p>
<p>Standalone illustration follows.</p><img src="cid:figure@example.test" style="display:block;width:240px" alt="Illustration of a blue rectangle"><p>Authored caption: Figure 1.</p>''')
    part=icons.get_body(preferencelist=('html',))
    def square_icon(size):
        im=Image.new('RGB',(size,size),'#FFFFFF');draw=ImageDraw.Draw(im)
        draw.rectangle((1,1,size-2,size-2),fill='#267347');draw.line((size//4,size//2,3*size//4,size//2),fill='white',width=max(1,size//10))
        buf=BytesIO();im.save(buf,format='PNG');return buf.getvalue()
    part.add_related(square_icon(64),maintype='image',subtype='png',cid='<icon@example.test>',disposition='inline',filename='file-icon.png')
    part.add_related(square_icon(16),maintype='image',subtype='png',cid='<tiny@example.test>',disposition='inline',filename='tiny-icon.png')
    part.add_related(image_bytes('Illustration'),maintype='image',subtype='png',cid='<figure@example.test>',disposition='inline',filename='illustration.png')
    cases.append(icons)
    for i, msg in enumerate(cases):
        for j, part in enumerate(msg.walk()):
            if part.get_content_maintype() == 'multipart':
                part.set_boundary(f'example-trial-{i}-{j}-boundary')
        (folder / f'{i:02d}.eml').write_bytes(msg.as_bytes())
    return folder
