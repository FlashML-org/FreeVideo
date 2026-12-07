"""The frame rate of a video stream, read the same way wherever a rate is needed."""
from fractions import Fraction


# The rates a guess is believed in: the range a continued video is read in (continuation_tail).
GUESS_RANGE = (10, 121)


def stream_rate(stream, guess_range=GUESS_RANGE):
    """The stream's average frame rate, else the rate the demuxer guessed; None when there is neither.

    A container can leave the average rate empty or zero (some screen recordings and re-muxed clips) while
    still giving a usable guess, so an empty average is not a reason to refuse the video. A guess is used
    only inside guess_range (None: any rate above zero); an average rate above zero is always used.
    """
    average = stream.average_rate
    if average is not None and average > 0:
        return Fraction(average)
    guessed = stream.guessed_rate
    if guessed is not None and guessed > 0 and (guess_range is None or guess_range[0] <= guessed <= guess_range[1]):
        return Fraction(guessed)
    return None
