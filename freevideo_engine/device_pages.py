"""The pages a device gets from the network proxy before FreeVideo itself: the password, the access link, and an address
waiting to be allowed on the computer (#1586). One language, the browser's; light or dark as it is set. Everything is in
the page: nothing is loaded from anywhere, and the only script is WAIT's."""
import base64
import hashlib
import html
import re
from pathlib import Path

from aiohttp import web

COPY = dict(
    en=dict(
        password_title='Enter the password', password_why='FreeVideo is protected by a password.', password='Password',
        remember='Remember on this device', submit='Open', incorrect='Incorrect password', retry='Too many attempts. Try again in {minutes} min.',
        link_title='Open FreeVideo from its access link',
        link_why='On the computer running FreeVideo, choose Phone access in the top bar, then scan the code or copy the link.',
        link_server='On a server without a screen, this shows the link:',
        wait_title='Allow this address on the computer', wait_why='On the computer running FreeVideo, choose Phone access in the top bar, then Allow.',
        wait='This page opens by itself once allowed', wait_server='On a server without a screen, run:',
        expired_title='Open the link again', expired='This request has expired.'),
    zh=dict(
        password_title='输入密码', password_why='FreeVideo 设置了密码。', password='密码',
        remember='在这台设备上记住', submit='打开', incorrect='密码不正确', retry='尝试次数过多，请 {minutes} 分钟后再试。',
        link_title='请用访问链接打开', link_why='在运行 FreeVideo 的电脑上点顶栏的“手机连接”，扫码或复制链接。',
        link_server='没有屏幕的服务器，运行这条命令可以看到链接：',
        wait_title='请在电脑上允许这个地址', wait_why='在运行 FreeVideo 的电脑上点顶栏的“手机连接”，再点“允许”。',
        wait='允许后，这里会自动打开', wait_server='没有屏幕的服务器，请在服务器上运行：',
        expired_title='请重新打开链接', expired='这次请求已过期。'))

STYLE = """:root{color-scheme:light dark;--bg:#e9edf3;--card:#fff;--ink:#14181f;--soft:#55606f;--well:#eef1f5;--line:#d5dbe3;--go:#0b6bcb;--bad:#b3261e}
.dark{display:none}
@media(prefers-color-scheme:dark){:root{--bg:#10151e;--card:#1b1f27;--ink:#eef2f8;--soft:#a3aebd;--well:#272c36;--line:#363d49;--bad:#ff9d94}.light{display:none}.dark{display:block}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:20px;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,'Segoe UI','Noto Sans CJK SC','PingFang SC','Microsoft YaHei',sans-serif}
main{width:100%;max-width:420px;padding:28px;border-radius:16px;background:var(--card);display:grid;gap:12px}
svg{height:20px;width:auto;justify-self:start;margin-bottom:8px}
h1{margin:0;font-size:20px;line-height:1.35}
p{margin:0;color:var(--soft)}
form{display:grid;gap:12px}
.addr{padding:12px 14px;border-radius:10px;background:var(--well);font-size:20px;font-weight:600;line-height:1.4;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.wait{display:flex;align-items:center;gap:8px;color:var(--ink)}
.wait i{flex:none;width:8px;height:8px;border-radius:50%;background:var(--go);animation:b 1.6s ease-in-out infinite}
.wait[hidden]{display:none}
@keyframes b{50%{opacity:.3}}
@media(prefers-reduced-motion:reduce){.wait i{animation:none}}
.srv{padding-top:12px;border-top:1px solid var(--line);font-size:13px}
code{display:block;margin-top:4px;font:600 13px/1.5 ui-monospace,Consolas,monospace;color:var(--ink);overflow-wrap:anywhere}
.bad{color:var(--bad)}
.bad:empty{display:none}
label{display:grid;gap:6px;font-size:13px;color:var(--soft)}
label.keep{display:flex;align-items:center;gap:8px;min-height:24px}
input[type=password]{width:100%;height:44px;padding:0 12px;border:1px solid var(--line);border-radius:10px;background:var(--well);color:inherit;font:16px system-ui,sans-serif}
button{height:44px;border:0;border-radius:10px;background:var(--go);color:#fff;font:600 16px system-ui,sans-serif}
:focus-visible{outline:2px solid var(--go);outline-offset:2px}"""

ADDRESS_PATH = '/m/address'
# Asks every three seconds whether the address was allowed, for a day at most, then says that it has expired.
WAIT = """(() => {
    const line = document.querySelector('.wait'), since = Date.now();
    const ask = async () => {
        if (Date.now() - since >= 86400000) {
            line.hidden = true;
            document.querySelector('h1').textContent = line.dataset.title;
            document.querySelector('.why').textContent = line.dataset.expired;
            return;
        }
        try {
            const answer = await fetch('/m/address', {cache: 'no-store'});
            if (!answer.ok || (await answer.json()).allowed) return location.reload();
        } catch { /* FreeVideo is starting again, or the network is away */ }
        setTimeout(ask, 3000);
    };
    setTimeout(ask, 3000);
})();"""


def language(request):
    """'zh' when the browser's most preferred language is Chinese, else 'en'."""
    first = request.headers.get('Accept-Language', '').split(',')[0].split(';')[0].strip().lower()
    return 'zh' if first == 'zh' or first.startswith('zh-') else 'en'


def digest(text):
    return "'sha256-%s'" % base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def logo():
    """The wordmark for each ground, inline; a folder without it only leaves the page without a picture."""
    drawn = ''
    for kind, name in (('light', 'freevideo-light.svg'), ('dark', 'freevideo.svg')):
        try:
            text = (Path(__file__).resolve().parents[1] / 'web' / 'assets' / name).read_text(encoding='utf-8')
        except OSError:
            continue
        drawn += re.sub(r'<\?xml.*?\?>', '', text).strip().replace('<svg ', '<svg class="%s" ' % kind, 1)
    return drawn


def page(request, body, *, status, script='', form=False):
    said = language(request)
    response = web.Response(status=status, content_type='text/html', text=(
        '<!doctype html><html lang="%s"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>FreeVideo</title><style>%s</style></head><body><main>%s%s</main>%s</body></html>') % (
            said, STYLE, logo(), body, '<script>%s</script>' % script if script else ''))
    response.headers['Cache-Control'] = 'no-store'
    # Chromium sends Origin: null from a no-referrer page, which the login would refuse.
    response.headers['Referrer-Policy'] = 'same-origin'
    response.headers['Content-Security-Policy'] = "default-src 'none'; style-src %s; %sform-action %s; base-uri 'none'; frame-ancestors 'none'" % (
        digest(STYLE), "script-src %s; connect-src 'self'; " % digest(script) if script else '', "'self'" if form else "'none'")
    return response


def words(request):
    return {key: html.escape(value) for key, value in COPY[language(request)].items()}


def password(request, action, *, incorrect=False, minutes=0, retry_after=0, status=401, back=''):
    copy = words(request)
    return page(request, (
        '<h1>{password_title}</h1><p>{password_why}</p><p class="bad" role="alert" data-retry-after="{after}">{message}</p>'
        '<form method="post" action="{action}">{back}<label>{password}<input type="password" name="password" autocomplete="current-password" required autofocus></label>'
        '<label class="keep"><input type="checkbox" name="remember" value="1" checked>{remember}</label>'
        '<button type="submit">{submit}</button></form>').format(
            **copy, after=retry_after, action=action, back='<input type="hidden" name="back" value="%s">' % html.escape(back) if back.startswith('/app/') else '',
            message=copy['retry'].format(minutes=minutes) if minutes else copy['incorrect'] if incorrect else ''), status=status, form=True)


def link(request):
    return page(request, '<h1>{link_title}</h1><p>{link_why}</p><p class="srv">{link_server}<code>freevideo status</code></p>'.format(**words(request)), status=401)


def waiting(request, address):
    return page(request, (
        '<h1>{wait_title}</h1><div class="addr">{address}</div><p class="why" role="status">{wait_why}</p>'
        '<p class="wait" data-title="{expired_title}" data-expired="{expired}"><i></i><span>{wait}</span></p>'
        '<p class="srv">{wait_server}<code>freevideo allow-address {address}</code></p>').format(**words(request), address=html.escape(address)),
        status=403, script=WAIT)
