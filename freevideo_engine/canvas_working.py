"""Whether an assistant is still at the message a person wrote on a canvas, told to its pages: {type: 'turn', turn, work}.

`work` is working from the moment the message is sent; done once the assistant listens for the next message and nothing
it started on that canvas is still being made, provided that it answered or changed the canvas: one that did neither is
told so once (owes), and the message has failed when it still says nothing. One that listens while what it started is made
and has said nothing since is told once that it is finished (results), so that it looks at it and says so; stopped when the person stopped it; failed when the assistant is gone
(disconnected, or not heard from for GONE seconds with nothing being made; done when it was SILENT after telling the person
of what it did). The latest message of a conversation
counts: a new one ends the one before. `missing` comes along when the assistant said what only the person can add,
such as a certain photo. Kept in memory: after a restart the work of an older message is unknown (None).

{type: 'doing', turn, code} says what it is at between two steps, only when that is known: look (it reads the canvas),
shots (it wrote the story and said that the shots come next), check (it looks at what was made). A step of its own
(CanvasOps.step) ends that; what it thinks before its first call nobody can tell."""
import asyncio
import threading
import time

EVERY = 1.0
GONE = 600.
SILENT = 180.               # and for one that has said its last word, with nothing being made: it went without listening again
KEPT = 200
NEXT = ('shots',)           # what an assistant can say itself, with the step before


class Working:
    def __init__(self, publish, making, seen, clock=time.monotonic, wake=lambda: None, here=lambda session: True):
        """publish(canvas, message); making(session, canvas): whether something is still being made there; seen():
        seconds since the assistant was last heard from, None when it is disconnected; here(session): whether the person
        is still in that conversation, the only one the assistant listens in."""
        self.publish, self.making, self.seen, self.clock, self.wake, self.here = publish, making, seen, clock, wake, here
        self.lock, self.rows, self.known, self.tasks = threading.Lock(), {}, {}, set()
        self.lacking = {}                   # turn -> what only the person can add, in the assistant's words

    def began(self, session, turn, canvas):
        """The person sent a message on `canvas`. Called on the server's loop."""
        self._end(session, 'done')
        row = dict(turn=turn, canvas=canvas, listening=None, doing=None, next=None, ran=False, read=False, answered=False, told=False, said=False,
                   finished=False, reported=True, runs=0)
        with self.lock:
            self.rows[session] = row
            self.known[turn] = 'working'
            while len(self.known) > KEPT:
                gone = next(iter(self.known))
                self.known.pop(gone)
                self.lacking.pop(gone, None)
        self.publish(canvas, dict(type='turn', turn=turn, work='working'))
        task = asyncio.get_running_loop().create_task(self._watch(session, row))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def listens(self, session, listening=True):
        """The assistant has read everything and waits for the next message, or no longer does."""
        with self.lock:
            row = self.rows.get(session)
            if row is not None and listening != (row['listening'] is not None):
                row['listening'] = self.clock() if listening else None

    def left(self, session, mine):
        """The assistant listens in `session`: it is no longer at what it was given, or not yet given, in another conversation
        of its own (`mine`)."""
        with self.lock:
            others = [(name, row) for name, row in self.rows.items() if name != session and row['listening'] is None]
        others = [row for name, row in others if mine(name)]
        with self.lock:
            for row in others:
                row['listening'] = self.clock()

    def reads(self, session):
        """The assistant has been given the message."""
        with self.lock:
            row = self.rows.get(session)
            if row is not None:
                row['read'] = True

    def answers(self, session):
        """The assistant said something to the person. What it says before it was given the message answers an earlier one."""
        with self.lock:
            row = self.rows.get(session)
            if row is not None and row['read']:
                row['answered'] = row['said'] = True
                row['reported'] = row['reported'] or row['finished']

    def owes(self, session):
        """Whether the assistant waits for the next message with nothing said or done about this one: said to it once."""
        with self.lock:
            row = self.rows.get(session)
            if row is None or not row['read'] or row['answered'] or row['told']:
                return False
            row['told'] = True
            return True

    def results(self, session, tell=True):
        """Whether what the assistant started is finished and it has told the person nothing since: said to it once."""
        with self.lock:
            row = self.rows.get(session)
            if row is None or not row['finished'] or row['reported']:
                return False
            row['reported'] = tell
            return True

    def stopped(self, session):
        self._end(session, 'stopped')

    def work(self, turn):
        with self.lock:
            return self.known.get(turn)

    def does(self, turn, code):
        """The assistant is at `code` for the message `turn`; None: at a step of its own, or waiting for what is made."""
        with self.lock:
            row = self._row(turn)
            if row is None or row['doing'] == code:
                return
            row['doing'] = code
        self.publish(row['canvas'], dict(type='doing', turn=turn, code=code))    # None too: the page stops saying it

    def looks(self, turn, results=False):
        """It reads the canvas, or `results`, what was made on it. After a run of its own only the results tell something:
        the canvas is read for its revision then."""
        with self.lock:
            row = self._row(turn)
            if row is None or row['next'] or row['ran'] and not results:
                return
            code = 'check' if row['ran'] else 'look'
        self.does(turn, code)

    def did(self, turn, then=None, *, wrote=False, ran=False):
        """A step of its own is done. `then`: what it said comes next, kept until it has written the next cards."""
        with self.lock:
            row = self._row(turn)
            if row is None:
                return
            row['ran'], row['answered'], row['said'] = row['ran'] or ran, True, False
            if ran:
                row['finished'] = row['reported'] = False
                row['runs'] += 1
            if wrote:
                row['next'] = then
            then = row['next']
        self.does(turn, then)

    def made(self, turn):
        """It waited until nothing was being made any more and has the results now."""
        with self.lock:
            row = self._row(turn)
            ran = row is not None and row['ran']
            if ran:
                row['next'], row['finished'] = None, True
        if ran:
            self.does(turn, 'check')

    def doing(self, turn):
        with self.lock:
            row = self._row(turn)
            return row and row['doing']

    def _row(self, turn):
        row = self.rows.get((turn or '').rpartition('.')[0])
        return row if row is not None and row['turn'] == turn else None

    def lacks(self, session, missing):
        with self.lock:
            row = self.rows.get(session)
            if row is not None:
                self.lacking[row['turn']] = missing

    def missing(self, turn):
        with self.lock:
            return self.lacking.get(turn)

    def _end(self, session, work, row=None):
        with self.lock:
            found = self.rows.get(session)
            if found is None or row is not None and found is not row:
                return
            del self.rows[session]
            self.known[found['turn']] = work
            missing = self.lacking.get(found['turn'])
        self.publish(found['canvas'], dict(type='turn', turn=found['turn'], work=work, **(dict(missing=missing) if missing else {})))

    async def _watch(self, session, row):
        while self.rows.get(session) is row:
            await asyncio.sleep(EVERY)
            listening, seen = row['listening'], self.seen()
            # A message that has just arrived wakes a waiting assistant: only one that keeps listening has finished.
            quiet = listening is not None and self.clock() - listening >= EVERY
            if row['ran'] and not row['finished']:
                runs = row['runs']
                if not await asyncio.to_thread(self.making, session, row['canvas']):
                    with self.lock:         # what it says from here on tells the person of it; not when it ran more meanwhile
                        row['finished'] = row['runs'] == runs
            if not row['read'] and seen is not None:
                continue            # no assistant has had it yet: it waits for the one that connects next
            over = row['said'] and row['reported'] and seen is not None and seen >= SILENT
            if not quiet and not over and seen is not None and seen < GONE:
                continue
            if quiet and not row['answered'] and not row['told'] and await asyncio.to_thread(self.here, session):
                continue            # it is told first that the person has no answer (owes)
            if not await asyncio.to_thread(self.making, session, row['canvas']):
                if quiet and not row['reported'] and await asyncio.to_thread(self.here, session):
                    self.wake()
                    continue        # it is told that it is finished (results)
                self._end(session, 'done' if (quiet or over) and row['answered'] else 'failed', row)
