"""Whether Windows refuses a path beyond 259 characters to a program that does nothing about it, as it does on most computers: only
there does a check of deep folders say something.   python -I deep_refused.py <an existing folder>"""
import os
import sys

folder = sys.argv[1]
while len(folder) < 200:
    folder = os.path.join(folder, 'a folder with a long name')
os.makedirs(folder, exist_ok=True)      # so far any program may
deep = os.path.join(folder, 'b' * 90)
try:
    os.mkdir(deep)
except OSError as error:
    print('a path of %d characters is refused here: %s' % (len(deep), error.strerror))
    sys.exit(0)
os.rmdir(deep)
print('VERDICT: CANNOT TELL (this computer takes a path of %d characters from any program)' % len(deep))
sys.exit(1)
