"""The frame rate of a video stream, read the same way wherever a rate is needed."""
from fractions import Fraction


def stream_rate(stream):
    """The stream's average frame rate, else the rate the demuxer guessed; None when neither is above zero.

    A container can leave the average rate empty or zero (some screen recordings and re-muxed clips) while
    still giving a usable guess, so an empty average is not a reason to refuse the video.
    """
    for rate in (stream.average_rate, stream.guessed_rate):
        if rate is not None and rate > 0:
            return Fraction(rate)
    return None
