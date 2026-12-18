// What the model takes: the one place the pages keep these numbers. Kept apart from the modules that use them, so a page
// that only counts references loads nothing else. tests/test_canvas_objects.py holds each against the engine's own.
// Pictures a card of a person gives a video (agent/drama.py person_pictures: the sheet and a face).
export const MAX_PICTURES_EACH = 2;
// Reference files in one video (agent/drama.py MAX_REFERENCES).
export const MAX_REFERENCES = 32;
// Reference sounds in one video (agent/drama.py MAX_VOICES).
export const MAX_VOICES = 3;
// Middle frames in one video (media_request.py MAX_MIDDLE).
export const MAX_MIDDLE = 3;
