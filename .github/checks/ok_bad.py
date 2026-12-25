"""What no_git_walk.py and desktop_refused.py share: clicks.py's person, whose checks end in OK or BAD. Not a check of its own.

Needs clicks.py, dialog.ps1 and back_check.py beside it. Standard library, and psutil, which clicks.py uses."""
import subprocess
import sys

from back_check import CannotTell
from clicks import Person, walk


class Walker(Person):
    def check(self, text, good, *facts):
        print('OK ' if good else 'BAD', text, *([] if good else [str(fact)[-1500:] for fact in facts]), flush=True)
        self.told += 1
        if not good:
            self.failed.append(text)
        return good

    def back(self, newest, code):
        """The way back, by the code the launcher's own key runs (back_check.BACK); it opens the earlier version itself."""
        self.mark()
        done = self.code(newest, code, newest.update, 'no')
        if done.returncode:
            raise CannotTell('%s did not go back: %s' % (newest.name, done.stderr[-1500:]))


def ended(person, versions, steps):
    """clicks.walk, where a check that could not go on is a BAD line too."""
    def told():
        try:
            steps()
        except CannotTell as error:
            print('BAD the check itself could not go on:', error, flush=True)
            raise
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print('BAD the check itself could not go on: %s: %s' % (type(error).__name__, error), flush=True)
            raise CannotTell(type(error).__name__) from error
    return walk(person, versions, told)


if __name__ == '__main__':
    sys.exit(__doc__)
