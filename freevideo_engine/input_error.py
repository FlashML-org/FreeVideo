"""A request value that cannot be used, with the input it came from: the page names that setting on its card.

InputError is a ValueError, so every caller that catches ValueError keeps working; input_name is one of the request's
keys (text, seed, seconds, width, base_steps, refine_steps, two_pass, preview, upscale_to). A validator that answers
with text instead of raising (generation.validate_inputs) keeps the name on an InputMessage, which is a str.
"""


class InputError(ValueError):
    def __init__(self, input_name, message):
        super().__init__(message)
        self.input_name = input_name


class InputMessage(str):
    """The text of a refused request, still carrying the input it came from ('' when it names none)."""
    input_name = ''


def message(error_or_text):
    """An InputMessage of an exception or a text, keeping its input_name."""
    shown = InputMessage(str(error_or_text))
    shown.input_name = getattr(error_or_text, 'input_name', '') or ''
    return shown
