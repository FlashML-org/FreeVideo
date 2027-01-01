"""A card asks the assistant that is connected to FreeVideo, on a real installation without a graphics card: nobody is connected, one connects as
its user would connect it, it takes what the card asks with the pictures, answers, says no, is stopped, and goes away.

    python agent_card_walk.py <installed engine folder> <new output folder>

The assistant is a stand-in that says what this script tells it; what it is connected with is the installation's own (the command that
FreeVideo's page gives for Claude Code). What a card asks is asked in the service as a card that is being made asks it (agent_ask, by STAND);
what the page shows of it is read by the page's own request. Prints OK or BAD for every step, VERDICT last."""
import base64
import http.cookiejar
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plugins_walk as walk
from plugins_walk import OUT, say

ASKS = 'Which of these is the thing to change? 把椅子换成适合这个房间的东西'
TASKS = '/freevideo/agent/card-tasks'
CARD = dict(canvas='walk-canvas', id='walk-card', title='视频编辑')
PLACE = dict(type='object', properties=dict(what=dict(type='string'), box=dict(type='array', items=dict(type='number'), minItems=4, maxItems=4)), required=['what', 'box'], additionalProperties=False)
ORDERS = OUT / 'orders'
# The page service, and beside it what a card's work would do: each order (a file) is asked on a thread of its own.
STAND = r'''
import json, os, runpy, sys, threading, time
from pathlib import Path
import freevideo_engine
ORDERS = Path(os.environ['WALK_ORDERS'])
def note(path, value):
    stage = path.with_suffix('.part')
    stage.write_text(json.dumps(value), encoding='utf-8')
    os.replace(stage, path)
def one(path):
    from freevideo_engine import agent_ask
    from freevideo_engine.agent.builtin_director import QuestionCancelled
    order, began, states, out = json.loads(path.read_text(encoding='utf-8')), time.monotonic(), [], {}
    try:
        ask = agent_ask.ask(order['card'], lambda: path.with_suffix('.stop').exists(), said=lambda state: states.append([state, round(time.monotonic() - began, 2)]), **order.get('more', {}))
        if ask is None:
            out['nobody'] = True
        else:
            out['value'] = ask(order['text'], order.get('pictures') or (), schema=order.get('schema'))
            out.update(why=getattr(ask, 'why', None), said=getattr(ask, 'said', None) if isinstance(getattr(ask, 'said', None), str) else None)
    except QuestionCancelled:
        out['stopped'] = True
    except Exception as error:
        out['error'] = '%s: %s' % (type(error).__name__, error)
    note(path.with_suffix('.done'), dict(out, states=states, seconds=round(time.monotonic() - began, 2)))
def look():
    seen = set()
    while True:
        for path in sorted(ORDERS.glob('*.json')):
            if path not in seen:
                seen.add(path)
                threading.Thread(target=one, args=(path,), daemon=True).start()
        time.sleep(.1)
threading.Thread(target=look, daemon=True).start()
sys.argv[0] = 'page_service'
runpy.run_module('freevideo_engine.page_service', run_name='__main__', alter_sys=True)
'''


class Installation(walk.Installation):
    def open(self):
        """As the walk of the plugins opens it, through STAND."""
        ORDERS.mkdir(exist_ok=True)
        stand, real = OUT / 'stand.py', walk.subprocess.Popen
        stand.write_text(STAND, encoding='utf-8')

        def started(command, **more):
            at = command.index('-m')
            more['env'].update(WALK_ORDERS=str(ORDERS))
            return real(command[:at] + [str(stand)] + command[at + 2:], **more)
        walk.subprocess.Popen = started
        try:
            return super().open()
        finally:
            walk.subprocess.Popen = real


class Order:
    """One question of a card."""
    number = 0

    def __init__(self, text=ASKS, **more):
        Order.number += 1
        self.path = ORDERS / ('%02d.json' % Order.number)
        part = self.path.with_suffix('.new')
        part.write_text(json.dumps(dict(card=CARD, text=text, **more)), encoding='utf-8')
        os.replace(part, self.path)

    def stop(self):
        self.path.with_suffix('.stop').write_text('')

    def done(self, seconds=45):
        end, path = time.monotonic() + seconds, self.path.with_suffix('.done')
        while time.monotonic() < end and not path.is_file():
            time.sleep(.1)
        return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {'nothing': True}


class Page:
    """What FreeVideo's own page sends."""
    def __init__(self, here):
        self.here = here
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = None
        self.csrf = self.ask('/freevideo/agent/session')[1]['csrf']

    def ask(self, path, body=None, timeout=60):
        headers = {'Accept': 'application/json', 'Content-Type': 'application/json', 'Origin': self.here.address, **({'X-FreeVideo-CSRF': self.csrf} if self.csrf else {})}
        request = urllib.request.Request(self.here.address + path, None if body is None else json.dumps(body).encode('utf-8'), headers)
        try:
            with self.opener.open(request, timeout=timeout) as answer:
                return answer.status, json.loads(answer.read() or b'{}')
        except urllib.error.HTTPError as error:
            text = error.read()[:900].decode('utf-8', 'replace')
            try:
                return error.code, json.loads(text)
            except ValueError:
                return error.code, text

    def shown(self):
        """What an Agent card shows: (who, [[card, state], ...])."""
        code, said = self.ask(TASKS)
        return (said.get('agent'), [[(row.get('card') or {}).get('id'), row.get('state')] for row in said.get('tasks') or ()]) if code == 200 else (code, said)


class Assistant:
    """An MCP client over the command FreeVideo names."""
    def __init__(self, command, env, folder):
        self.errors = open(OUT / 'assistant.log', 'ab')
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors, env=env, cwd=str(folder), encoding='utf-8')
        self.answers, self.came, self.number = {}, threading.Condition(), 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            with self.came:
                self.answers[row.get('id')] = row
                self.came.notify_all()
        with self.came:
            self.answers['ended'] = True
            self.came.notify_all()

    def send(self, method, params=None, notice=False):
        self.number += 1
        row = dict(jsonrpc='2.0', method=method, params=params or {}, **({} if notice else {'id': self.number}))
        self.process.stdin.write(json.dumps(row) + '\n')
        self.process.stdin.flush()
        return self.number

    def answer(self, number, seconds=90):
        with self.came:
            self.came.wait_for(lambda: number in self.answers or 'ended' in self.answers, seconds)
            return (self.answers.get(number) or {}).get('result') or {'nothing': self.answers.get(number)}

    def call(self, name, arguments, seconds=90):
        return self.answer(self.send('tools/call', dict(name=name, arguments=arguments)), seconds)

    def take(self, seconds=60):
        """(what a card asks, the pictures with it): it waits for its user, as it is told to, until that comes."""
        end = time.monotonic() + seconds
        while time.monotonic() < end and self.process.poll() is None:
            said = self.call('freevideo_wait', {}, max(1, end - time.monotonic()))
            task = (said.get('structuredContent') or {}).get('card_task')
            if task:
                return task, [base64.b64decode(part['data']) for part in said.get('content', ()) if part.get('type') == 'image']
        return None, []


def sizes(here, pictures):
    """[width, height] of each, read by the installation's Python."""
    folder = OUT / 'seen'
    folder.mkdir(exist_ok=True)
    paths = []
    for data in pictures:
        paths.append(folder / ('%d.bin' % len(list(folder.iterdir()))))
        paths[-1].write_bytes(data)
    asked = subprocess.run([here.python, '-I', '-X', 'utf8', '-c', 'import json,sys\nfrom PIL import Image\nprint(json.dumps([Image.open(p).convert("RGB").size for p in sys.argv[1:]]))', *map(str, paths)],
                           capture_output=True, encoding='utf-8', errors='replace', timeout=120)
    return json.loads(asked.stdout) if asked.returncode == 0 else [asked.stderr[-400:]]


def refused(said):
    return said.get('isError') is True


def not_taken(said):
    return refused(said) or (said.get('structuredContent') or {}).get('taken') is False


def steps(here):
    page = Page(here)
    say(page.shown() == (None, []), 'nobody is connected, and the card can say that', page.shown())
    said = Order().done()
    say(said.get('nobody') is True and said['seconds'] < 5, 'asked without one it says so at once', said)

    code, told = page.ask('/freevideo/agent/connect')
    server = told['mcp_json']['mcpServers']['freevideo']
    command, env = [server['command'], *server['args']], {name: value for name, value in os.environ.items() if name.upper() not in ('GITHUB_TOKEN', 'GH_TOKEN', 'PYTHONPATH', 'PYTHONHOME')}
    print('   ', 'connected with', command, flush=True)
    env.update(server.get('env') or {})
    if os.environ.get('FV_SOURCE'):         # a trial without an installation: its Python knows no FreeVideo of its own
        command.remove('-I')
        env['PYTHONPATH'] = os.environ['FV_SOURCE']
    somewhere = OUT / 'a folder of the person'
    somewhere.mkdir()
    one = Assistant(command, env, somewhere)
    try:
        said = one.answer(one.send('initialize', dict(protocolVersion='2025-06-18', capabilities={}, clientInfo=dict(name='claude-code', version='2.1.0'))))
        say('serverInfo' in said, 'the assistant is connected by the command the page gives', said.get('serverInfo'), said.get('nothing'))
        one.send('notifications/initialized', notice=True)
        listed = {tool['name'] for tool in one.answer(one.send('tools/list')).get('tools', ())}
        say({'freevideo_wait', 'freevideo_card_answer'} <= listed, 'it has the two tools this takes', sorted(listed)[:40])
        got = {}

        def waiting():
            got.clear()
            def work():
                got['task'], got['pictures'] = one.take()
                got['at'] = time.monotonic()
            thread = threading.Thread(target=work, daemon=True)
            thread.start()
            return thread

        ready = lambda: here.until(lambda: isinstance(page.shown()[0], dict) and page.shown()[0].get('ready') is True, 30)

        # one: pictures, and an answer of a given form
        thread = waiting()
        say(ready(), 'it waits, and the card can say who it is', page.shown())
        began, order = time.monotonic(), Order(pictures=['walk-picture.png', 'walk-large.jpg'], schema=PLACE)
        thread.join(70)
        task, pictures = got.get('task') or {}, got.get('pictures') or []
        if not say(task.get('asks') == ASKS and got['at'] - began < 10, 'the assistant has it, every letter as written', {key: task.get(key) for key in ('id', 'asks', 'card', 'seconds')}, round(got.get('at', 0) - began, 2), order.done(1)):
            return
        shown = sizes(here, pictures)
        say(len(shown) == 2 and all(isinstance(size, list) and 64 <= max(size) <= 1024 for size in shown), 'with both pictures, the large one made smaller', shown, task.get('pictures'))
        say(str(here.base) not in json.dumps(task) and json.dumps(str(here.base))[1:-1] not in json.dumps(task), 'it is told no folder of this computer')
        say(page.shown()[1] == [[CARD['id'], 'working']], 'the card can say what it is doing', page.shown())
        meanwhile = one.call('freevideo_generate', dict(prompt='A red kite over a beach.', seconds=2))
        say(refused(meanwhile), 'until it has answered it changes nothing else', str(meanwhile)[:400])
        wrong = one.call('freevideo_card_answer', dict(id=task['id'], value=dict(what='chair')))
        say(refused(wrong), 'an answer of another form is given back', str(wrong)[:400])
        value = dict(what='左边那把椅子', box=[.25, .5, .2, .3])
        said = one.call('freevideo_card_answer', dict(id=task['id'], value=value))
        say(not refused(said) and 'nothing' not in said, 'it answers', str(said)[:300])
        seen = order.done()
        say(seen.get('value') == value and [state for state, _ in seen['states']] == ['waiting', 'working'], 'the card has that answer', seen)
        again = one.call('freevideo_card_answer', dict(id=task['id'], value=value))
        say(not_taken(again), 'a second answer is not taken', str(again)[:300])
        say(page.shown()[1] == [], 'nothing is being asked any more', page.shown())

        # two: words, with a place
        thread = waiting()
        ready()
        order = Order(pictures=['walk-picture.png'])
        thread.join(70)
        one.call('freevideo_card_answer', dict(id=got['task']['id'], text='the chair', place=dict(picture=0, box=[.25, .5, .2, .3])))
        seen = order.done().get('value') or {}
        say(seen.get('text') == 'the chair' and (seen.get('place') or {}).get('box') == [.25, .5, .2, .3], 'words and a place', seen)

        # three: stopped
        thread = waiting()
        ready()
        order = Order()
        thread.join(70)
        order.stop()
        seen = order.done(10)
        say(seen.get('stopped') is True, 'stopped by the person', seen)
        late = one.call('freevideo_card_answer', dict(id=got['task']['id'], text='late'))
        say(not_taken(late), 'what comes after that is not taken', str(late)[:300])

        # four: it says no
        thread = waiting()
        ready()
        order = Order()
        thread.join(70)
        one.call('freevideo_card_answer', dict(id=got['task']['id'], declined='There is no chair in it.'))
        seen = order.done()
        say(seen.get('value') is None and seen.get('why') == 'declined' and 'no chair' in str(seen.get('said')), 'it says no, and why', seen)

        # five: only files of the input folder
        seen = Order(pictures=['../home/x.png']).done()
        say(not seen.get('value') and not seen.get('nothing'), 'a file outside the input folder is not sent', seen)
    finally:
        one.process.stdin.close()
        try:
            one.process.wait(20)
        except subprocess.TimeoutExpired:
            one.process.kill()
            say(False, 'the assistant\'s side ends with it')
    began = time.monotonic()
    seen = Order().done(50)
    say(seen.get('nobody') is True or seen.get('why') in ('away', 'busy'), 'it has gone: a card that asks does not wait for ever', seen)
    gone = here.until(lambda: (page.shown()[0] or {}).get('ready') is not True, 110)       # it counts as there for 90 seconds after its last word
    say(gone, 'and the card does not go on saying that it waits', page.shown(), round(time.monotonic() - began, 1))


def main():
    here = Installation()
    try:
        made = here.media(do='make', source=str(here.source / 'web/assets/tour/cc-speech.mp4'), folder=str(here.base / 'input'))
        if not say('error' not in made, 'a clip and a picture to ask about', made):
            return
        subprocess.run([here.python, '-I', '-X', 'utf8', '-c', 'import sys\nfrom PIL import Image\nImage.open(sys.argv[1]).convert("RGB").resize((3000, 1740)).save(sys.argv[2])',
                        str(here.base / 'input' / 'walk-picture.png'), str(here.base / 'input' / 'walk-large.jpg')], check=True, timeout=60)
        here.open()
        steps(here)
    except Exception:       # noqa: BLE001
        traceback.print_exc()
        walk.bad.append('the walk did not get to its end')
    finally:
        here.close()
        if walk.bad:
            for name in ('service.log', 'assistant.log'):
                if (OUT / name).is_file():
                    print('--- the end of ' + name + '\n' + (OUT / name).read_text(encoding='utf-8', errors='replace')[-4000:], flush=True)


if __name__ == '__main__':
    OUT.mkdir(parents=True)
    main()
    print('VERDICT:', 'FAIL: ' + '; '.join(walk.bad) if walk.bad else 'PASS', flush=True)
    sys.exit(bool(walk.bad))
