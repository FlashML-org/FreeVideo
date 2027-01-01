"""Per-child proxy routes; never edit the user's shell or Git configuration."""
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
from urllib import request
from urllib.parse import urlsplit
from . import execution_paths, shared_file


PROXY_KEYS = ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy',
              'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')
MODES = ('auto', 'proxy', 'direct')
GIT_PROXY_PATTERN = r'^(http\..*proxy|https\.proxy|remote\..*\.proxy|core\.gitproxy)$'


def local_addresses():
    """IPv4 interfaces served by the launcher's 0.0.0.0 proxy, on every OS."""
    import ipaddress
    import psutil
    from .lora_add import FAKE_IP       # the adapter of a TUN proxy, which takes the default route and which no other device can reach
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(('8.8.8.8', 80))
            found.append(route.getsockname()[0])
    except OSError:
        pass
    try:
        found.extend(row.address for rows in psutil.net_if_addrs().values() for row in rows
                     if row.family == socket.AF_INET)
    except OSError:
        pass
    result = []
    for host in found:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            continue
        if ip.version == 4 and not (ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip in FAKE_IP):
            result.append(str(ip))
    return list(dict.fromkeys(result))


def bypass_local(environ, *addresses):
    """Keep this computer's UI traffic local without changing download routes."""
    env = dict(environ)
    if not configured(env):
        # A lone NO_PROXY makes urllib and its users skip the proxy saved in the
        # operating system, so add exceptions only beside a proxy variable.
        return env
    import ipaddress
    import psutil
    hosts = ['localhost', '127.0.0.1', '::1', '0.0.0.0', '::', *addresses]
    try:
        hosts.extend(row.address.split('%', 1)[0] for rows in psutil.net_if_addrs().values()
                     for row in rows if row.family in (socket.AF_INET, socket.AF_INET6))
    except OSError:
        pass
    existing = ','.join(env.get(key, '') for key in ('no_proxy', 'NO_PROXY'))
    entries = [value.strip() for value in existing.split(',') if value.strip()]
    for host in hosts:
        if host:
            entries.append(host)
            try:
                if ipaddress.ip_address(host).version == 6:
                    entries.append('[' + host + ']')
            except ValueError:
                pass
    env['no_proxy'] = env['NO_PROXY'] = ','.join(dict.fromkeys(entries))
    return env


FILE = 'proxy-address.json'      # in the launcher's own folder: this person's, for every installation, and in no report
SCHEMES = ('http', 'https', 'socks5', 'socks5h')
HIDDEN = '\u2022' * 4             # in place of a password that is shown


def address(text):
    """The proxy a person typed as an address ('' for none); one without a scheme is an HTTP proxy. ValueError: it is none."""
    text = str(text or '').strip()
    if not text:
        return ''
    wrong = 'Enter a proxy address such as http://127.0.0.1:7890'
    if len(text) > 512 or not text.isprintable() or re.search(r'[\s\\"\'<>]', text):
        raise ValueError(wrong)
    try:
        parts = urlsplit(text if '://' in text else 'http://' + text)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError(wrong) from None
    if parts.scheme not in SCHEMES or not host or not port or parts.path not in ('', '/') or parts.query or parts.fragment:
        raise ValueError(wrong)
    return '%s://%s' % (parts.scheme, parts.netloc)


def _chosen_file():
    from .desktop_runtime import launcher_root
    from .long_paths import io_path
    return io_path(Path(launcher_root()) / FILE)


def chosen():
    """The address the person typed in the settings, or ''."""
    try:
        return address(json.loads(shared_file.read_text(_chosen_file(), tries=3))['address'])
    except (OSError, ValueError, KeyError, TypeError):
        return ''


def choose(text):
    """Keep the address the person typed, '' to go back to the system's proxy; it may hold a password, so only this
    account reads the file. Returns what `shown` does."""
    value, path = address(text), _chosen_file()
    if HIDDEN in value:
        if value != shown():        # a password that was shown hidden is not one that was typed
            raise ValueError('Enter the proxy address with its password')
        return value
    if value:
        from .agent import private_file     # on Windows a new file takes the folder's permissions, which others may read
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name('%s.%s' % (path.name, secrets.token_hex(8)))
        try:
            with os.fdopen(private_file.create(part), 'w', encoding='utf-8') as stream:
                json.dump(dict(address=value), stream)      # made for this account alone from the start
            shared_file.replace(part, path)
        except BaseException:
            try:
                os.unlink(part)     # it may hold a password
            except OSError:
                pass
            raise
    else:
        shared_file.patiently(lambda: path.unlink(missing_ok=True))
    return shown()


def shown():
    """The address typed by the person as a window may show it: without its password."""
    value = chosen()
    if not value:
        return ''
    parts = urlsplit(value)
    signed, at, place = parts.netloc.rpartition('@')
    name, colon, _ = signed.partition(':')
    return '%s://%s%s' % (parts.scheme, name + (':' + HIDDEN if colon else '') + at, place)


def _with_chosen(env):
    """The address the person typed goes before the environment's and the system's. A SOCKS proxy also looks the names up
    (socks5h), as an HTTP one does."""
    value = '' if env.get('FREEVIDEO_PROXY_ROUTE') == 'direct' else chosen()
    if not value:
        return env
    value = re.sub(r'^socks5:', 'socks5h:', value)
    env = {key: held for key, held in env.items() if key.lower() not in ('http_proxy', 'https_proxy', 'all_proxy')}
    for name in ('all',) if value.startswith('socks') else ('http', 'https'):
        env[name + '_proxy'] = env[name.upper() + '_PROXY'] = value
    # FreeVideo's own services on this computer are never asked through it.
    kept = [host.strip() for key in ('no_proxy', 'NO_PROXY') for host in env.get(key, '').split(',') if host.strip()]
    env['no_proxy'] = env['NO_PROXY'] = ','.join(dict.fromkeys([*kept, 'localhost', '127.0.0.1', '::1', '[::1]']))
    return env


def handlers():
    """The typed address for urllib.request.build_opener, or None without one: urllib then finds the system's by itself."""
    value = chosen()
    if not value:
        return None
    if value.startswith('socks'):
        from .socks_proxy import Handler
        return [request.ProxyHandler({}), Handler(value)]
    return [request.ProxyHandler(dict(http=value, https=value))]


def _git_through_chosen(env):
    """Git asks its own settings before the environment, and one that no longer works is a common reason to type an address."""
    chosen_env = _with_chosen(env)
    if chosen_env is env:
        return env
    value = next(chosen_env[key] for key in ('https_proxy', 'all_proxy') if key in chosen_env)
    return git_environment(env, {key: value for key in dict.fromkeys(['http.proxy', 'remote.origin.proxy', *git_proxy_keys(env)])})


def inherited(environ=None):
    from .linux_bundle import child_environment
    env = _with_chosen(child_environment(environ))
    # GUI processes on Windows often have no proxy environment variables.
    # Read the user's OS proxy without editing its settings. Explicit child
    # overrides (including NO_PROXY) always take precedence.
    if not any(k in env for k in PROXY_KEYS):
        reader = getattr(request, 'getproxies_registry' if sys.platform == 'win32'
                         else 'getproxies_macosx_sysconf' if sys.platform == 'darwin' else '', None)
        if reader:
            try:
                for name, value in reader().items():
                    if name in ('http', 'https', 'all', 'no') and value:
                        env[name + '_proxy'] = str(value)
            except (OSError, ValueError):
                pass
    for name in ('http', 'https', 'all', 'no'):
        lower, upper = name + '_proxy', name.upper() + '_PROXY'
        if lower not in env and upper in env:
            env[lower] = env[upper]
    return env


def origin(environ=None, *, git=False):
    """Where the inherited route's proxy comes from, as a kind only: 'git-config' (Git's own proxy settings, which Git
    uses before the environment), 'environment' (HTTP_PROXY and the like), 'system' (the operating system's proxy, read
    as inherited() reads it), 'chosen' (typed in FreeVideo's settings), or None without a proxy. The address itself is never returned: it can hold a
    password."""
    from .linux_bundle import child_environment
    env = child_environment(environ)
    if _with_chosen(env) is not env:
        return 'chosen'
    if git and git_proxy_keys(env):
        return 'git-config'
    if any(v for k, v in env.items() if k.lower() in ('http_proxy', 'https_proxy', 'all_proxy')):
        return 'environment'
    if any(v for k, v in inherited(env).items() if k.lower() in ('http_proxy', 'https_proxy', 'all_proxy')):
        return 'system'
    return None


def configured(environ=None):
    env = os.environ if environ is None else environ
    return any(v for k, v in env.items() if k.lower() in ('http_proxy', 'https_proxy', 'all_proxy'))


def git_proxy_keys(env):
    """Read names only. URL-scoped keys themselves can contain credentials."""
    if not shutil.which('git', path=env.get('PATH')):
        return []
    try:
        result = execution_paths.run(['git', 'config', '--null', '--name-only', '--get-regexp', GIT_PROXY_PATTERN],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
        return list(dict.fromkeys(k for k in result.stdout.decode('utf-8', errors='replace').split('\0')
                                 if k and '\n' not in k and '\r' not in k)) if result.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        return []


def git_environment(environ, settings):
    env = dict(environ)
    index = int(env.get('GIT_CONFIG_COUNT', 0))
    if not 0 <= index <= 1024:
        raise ValueError('Invalid inherited Git configuration count')
    for key, value in settings.items():
        env['GIT_CONFIG_KEY_' + str(index)] = key
        env['GIT_CONFIG_VALUE_' + str(index)] = value
        index += 1
    env['GIT_CONFIG_COUNT'] = str(index)
    return env


def direct(environ=None, *, git=False, keys=None):
    env = inherited(environ)
    for key in list(env):
        if key.lower() in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'):
            env.pop(key)
    # Also suppress OS-discovered HTTP proxies in clients that consult them.
    env.update(NO_PROXY='*', no_proxy='*')
    env['FREEVIDEO_PROXY_ROUTE'] = 'direct'
    # pip can also obtain a proxy from its own configuration file.
    env.pop('PIP_PROXY', None)
    env['PIP_CONFIG_FILE'] = os.devnull
    if git:
        keys = git_proxy_keys(env) if keys is None else keys
        env.pop('GIT_PROXY_COMMAND', None)
        parameters = env.get('GIT_CONFIG_PARAMETERS')
        if parameters:
            # Git propagates -c options as shell-quoted key=value words. Keep
            # unrelated options, remove only proxy settings for this child.
            try:
                values = shlex.split(parameters)
            except ValueError:
                values = []  # Malformed inherited arguments cannot be used by Git.
            values = [v for v in values if not re.match(GIT_PROXY_PATTERN, v.split('=', 1)[0], re.I)]
            env['GIT_CONFIG_PARAMETERS'] = ' '.join(shlex.quote(v) for v in values)
        try:
            valid_count = 0 <= int(env.get('GIT_CONFIG_COUNT', 0)) <= 1024
        except ValueError:
            valid_count = False
        if not valid_count:
            for key in list(env):
                if key == 'GIT_CONFIG_COUNT' or key.startswith(('GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_')):
                    env.pop(key)
        overrides = {key: '' for key in ['http.proxy', 'https.proxy', 'remote.origin.proxy', *keys]}
        overrides['core.gitproxy'] = 'none'
        env = git_environment(env, overrides)
    return env


def routes(environ=None, *, git=False, mode='auto'):
    if mode not in MODES:
        raise ValueError('Unknown download connection mode')
    if mode == 'proxy':
        return ['inherited']
    if mode == 'direct':
        return ['direct']
    env = inherited(environ)
    return ['inherited', 'direct'] if configured(env) or env.get('PIP_PROXY') or (git and (env.get('GIT_PROXY_COMMAND') or git_proxy_keys(env))) else ['inherited']


def environment(environ, route, *, git=False):
    if route not in ('inherited', 'direct'):
        raise ValueError('Unknown proxy route')
    if route == 'direct':
        return direct(environ, git=git)
    env = inherited(environ)
    return _git_through_chosen(env) if git else env
