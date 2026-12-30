"""The change that makes other prepared weights out of the ones an installation has: H3 itself out of the usual whole ones.

One file for all weight files. It holds what differs (written as in weight_delta), whole tensors under their own names, and the
header of every weight file it leads to. Nothing is made on the disk: a layer is read from the whole file and the change
(weight_own), and comes out as the very bytes of the published weights. The names are those of the published model.
"""
FORMAT = 'freevideo-int8-upgrade-1'
HEAD = 'head/'


class Damaged(ValueError):
    """The weights or the change are not the ones they should be."""


def official(name):
    """The name of a tensor of the published model; the usual prepared weights keep the published attention inside theirs."""
    return name.replace('.attn.orig.', '.attn.')
