// What the model takes: the one place the pages keep these numbers. Kept apart from the modules that use them, so a page
// that only counts references loads nothing else. tests/test_canvas_objects.py holds each against the engine's own.
// Pictures a card of a person gives a video (agent/drama.py person_pictures: the sheet and a face).
export const MAX_PICTURES_EACH = 2;
// Reference files in one video (agent/drama.py MAX_REFERENCES).
export const MAX_REFERENCES = 32;
// Cards a media list may hold, those switched off included (media_request.py MAX_LISTED).
export const MAX_LISTED = 256;
// Why nothing more can be added to a media list: 'used' (as many cards are on as one video takes), 'list' (the list itself
// is full), or null. A card that is switched off is not sent, so it does not count towards the first.
// A first, last or middle frame is no reference.
export const mediaFull = rows => rows.filter(row => row.enabled !== false && !['first', 'last', 'middle'].includes(row.role)).length >= MAX_REFERENCES ? 'used'
    : rows.length >= MAX_LISTED ? 'list' : null;
// Reference sounds in one video (agent/drama.py MAX_VOICES).
export const MAX_VOICES = 3;
// First-pass steps: the engine takes any whole number; as many digits as the field has room for.
export const STEPS_MOST = 9999;
// The longest side of a video, what its file holds (geometry.py LONGEST_SIDE).
export const LONGEST_SIDE = 16384;
// Pictures one image takes, by model (image_gen/service.py MAX_IMAGES, H3_MAX_IMAGES; MOSS-Image reads none).
export const QWEN_IMAGE_PICTURES = 4;
export const H3_IMAGE_PICTURES = 16;
