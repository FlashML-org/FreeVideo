"""Image generation (Qwen-Image 2.1 Turbo): model parts, planning and the on-demand pack; importing this package loads nothing."""

# One JSON line between the service and its image worker. Escaped text is up to six bytes a character, so this is
# several times the largest request the page or the API can send; it only stops a runaway line.
LINE_LIMIT = 8 * 1024 * 1024
