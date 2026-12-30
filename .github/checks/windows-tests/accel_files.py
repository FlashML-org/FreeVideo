"""What an installation of an earlier version kept in accel.json: one stack in use for every video, and one that waited for its files."""
import secrets


def in_use(sets, stack):
    def change(value):
        value['using'] = dict(stack=[dict(entry) for entry in stack], at=secrets.token_hex(4)) if stack else None
        value.pop('wanted', None)
    sets.change(change)


def wanted(sets, stack, rows=(), ours=()):
    sets.change(lambda value: value.update(wanted=dict(stack=[dict(entry) for entry in stack], rows=list(rows), ours=list(ours))))
