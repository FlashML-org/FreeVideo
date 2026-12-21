"""Pictures of a cast card made by the image model: one place for the view prompts and sizes.

The front view comes from the description (or from a user's photo, edited into a clean card); every
other view of a character is an edit of the front picture, so they show the same person. A setting is
a single wide picture from text.
"""

import re

from . import cast_subject

# A character's four views, as on the new-character dialog's 1 x 4 sheet (face close-up | front | side | back); the front
# is made first, from the description or a photo, and the other three are edits of it.
VIEWS = ('front', 'face', 'side', 'back')
SETTING_VIEWS = ('scene',)
PROP_VIEWS = ('prop',)

SIZES = {
    'front': (832, 1472),
    'side': (832, 1472),
    'back': (832, 1472),
    'face': (1024, 1280),  # 4:5, the sheet's face cell (about 1.4 times as wide as a full-body one)
    'scene': (1344, 768),
    'prop': (1024, 1024),
}

BACKDROP = 'in front of a plain light grey studio backdrop, even soft studio light, sharp focus, no text'
SAME = (' Keep the same person, facial features, hairstyle, clothes and accessories. Full body standing, '
        'feet visible, plain light grey background, soft even light. One photograph of one person.')

_VIEW_TEXT = {
    'side': ('将图1中的同一个人完全转向画面左边，呈现90度正侧面。鼻尖、胸口、脚尖朝向画面左边，'
             '只能看见一只眼睛，近侧肩膀遮住远侧肩膀。'),
    'back': ('将图1中的同一个人整个身体转过180度，完全背对镜头。'
             '头、肩膀、躯干、臀部和双脚一起转过去，后脑勺、发旋、颈后、背部、肩胛骨、臀部和脚后跟朝向镜头。'
             '头和身体方向一致。看不到脸、胸口、衣服前襟、前面的扣子或衣领开口，耳朵只露边缘。只展示衣服背面。'),
    'face': None,  # its own prompt below: a close-up has no turn, no body and no clothes to keep
}
# The face close-up: the head fills the picture. The old words ("framed from shoulders upward", with the turned views'
# "head, shoulders, torso and feet" and "clothing details") came back as a half-length picture, the face a quarter of the
# width; "the top of the head to just below the chin", edited from the same front picture, is a close-up.
FACE = ('Same person as image 1: the same face and hair. A tight close-up headshot of this person: the face fills most '
        'of the frame, from the top of the head to just below the chin, the head centred and facing the camera, the eyes '
        'looking at the camera, a neutral expression. Treat image 1 as the identity reference and preserve the facial '
        'proportions, age, skin tone, hairline, hairstyle and %s. Plain light grey studio backdrop, even soft studio '
        'light, sharp focus. One photograph of one person, no text, no collage.')

_HAS_GLASSES = re.compile(r'\b(?:eye|sun)?glasses\b|眼镜|太阳镜', re.IGNORECASE)
_NO_GLASSES = re.compile(
    r'\b(?:no|without|not wearing|does not wear)\s+(?:[\w-]+\s+){0,3}(?:eye|sun)?glasses\b'
    r'|(?:不戴|不佩戴|未戴|没有|无)[^，。；,.;]{0,8}(?:眼镜|太阳镜)', re.IGNORECASE)


def _eyewear(card):
    description = card.get('description') or ''
    if _HAS_GLASSES.search(description) and not _NO_GLASSES.search(description):
        return 'wearing the same glasses'
    if card.get('photo') and not _NO_GLASSES.search(description):
        # The front comes from a user's photo and the text is silent: the truth is in the picture,
        # and naming glasses either way makes the model add or drop them.
        return 'the same face exactly as in image 1, with nothing added to it or removed from it'
    return 'bare eyes, no glasses'


def size(view):
    return SIZES[view]


def uses_front(view):
    """Whether the view is an edit of the card's front picture (false for the front itself and for scenes)."""
    return view in _VIEW_TEXT


def _who(card):
    return (card.get('description') or card['name']).strip().rstrip('.')


def view_prompt(card, view):
    """The prompt for one view of a card (a dict with name, description, kind)."""
    who = _who(card)
    if card.get('kind') == 'setting':
        # The time, weather, light and colour the description gives are the point of a scene: only the people and text are barred.
        return '%s. A wide view of the place, no people, sharp focus, no text.' % who
    if card.get('kind') == 'prop':
        return ('%s. The single object alone, centred, in front of a plain light grey backdrop, even soft light, '
                'sharp focus, no people, no text.' % who)
    subject = cast_subject.subject_of(card.get('description') or '')
    if subject != cast_subject.PERSON and not card.get('photo'):
        if view not in VIEWS:
            raise ValueError('unknown view')
        return animal_prompt(subject, who, view)
    if view == 'front':
        # A person drawn from a description that names no clothes is told to keep the clothes the description gives, or else to
        # wear the outfit of their profession or role (everyday clothes when there is none), so no picture of a person is bare;
        # the other views keep the front's clothes. The sentence agrees with any clothes the words name, so none are looked for.
        wear = cast_subject.WEAR_SENTENCE if cast_subject.needs_everyday_clothes(card.get('description') or card.get('name') or '') else ''
        return ('%s. %sThe person stands alone, the whole body from head to feet, facing the camera, neutral pose '
                'with the arms relaxed, %s.' % (who, wear, BACKDROP))
    if view not in _VIEW_TEXT:
        raise ValueError('unknown view')
    eyewear = _eyewear(card)
    if view == 'face':
        return FACE % eyewear
    if view == 'side':
        return (_VIEW_TEXT[view] + eyewear + '.保持同一张脸、发型、衣服和配件。全身站立，双脚入画，'
                '浅灰纯色背景，均匀柔光，只画一个人的一张照片。')
    return '%s %s.%s' % (_VIEW_TEXT[view], eyewear, SAME)


# A real animal's views. A four-legged animal stands on its four legs; a bird perches on two with the wings folded; a fish
# swims. None of them has arms, shoulders, hands or clothes, and the words never say "person". Each view keeps the colours
# and markings of the front (face and front are the pictures the edit sees, numbered as the dialog numbers them).
_ANIMAL_BODY = {
    cast_subject.ANIMAL: ('stands alone on all four legs in a natural animal pose', 'from the ears to the paws and the tail',
                          'the nose, chest and front paws', 'the back of the head, the ears, the back, the hind legs and the tail'),
    cast_subject.BIRD: ('perches alone on two legs, the wings folded, in a natural bird pose', 'from the beak to the feet and the tail feathers',
                        'the beak, chest and feet', 'the back of the head, the folded wings, the back and the tail feathers'),
    cast_subject.FISH: ('swims alone, the fins spread, in a natural swimming pose', 'from the mouth to the tail fin',
                        'the mouth and the head', 'the back, the dorsal fin and the tail fin'),
}
ANIMAL_REFS = {'front': [], 'face': ['front'], 'side': ['face', 'front'], 'back': ['face', 'front']}


def animal_prompt(subject, who, view, *, h3=False):
    """The prompt for one view of an animal card. The close-up comes in two languages, as the person's does: Chinese for
    H3 Image, English for Qwen-Image; the numbered pictures are the close-up (1) and the front (2)."""
    stands, extent, leading, rear = _ANIMAL_BODY[subject]
    end = 'A real photograph of one animal, sharp focus.'
    if view == 'front':
        return ('%s. One real animal %s, facing the camera, the whole body %s, %s. %s' % (who, stands, extent, BACKDROP, end))
    same = ('<Picture 1> is a close-up of this animal\'s head and <Picture 2> is the full-body front view of the same animal. ')
    if view == 'face':
        if h3:
            return ('把<Picture 1>中的动物改成同一只动物的近景正面特写：画面从头顶到嘴部，再带一点胸口，动物正对镜头，眼睛平视镜头。'
                    '毛色或羽毛、花纹、脸型、眼睛、鼻子或喙、耳朵都与<Picture 1>一致。背景是干净的浅灰色，细节清晰，真实照片。')
        return ('Image 1 shows the animal. A tight close-up portrait of this animal: the whole head fills most of the picture, '
                'facing the camera at eye level; the fur or feathers, the markings, the eyes, the nose or beak and the ears match '
                'image 1. On a plain light grey studio backdrop with soft even light, sharp focus. One picture of one animal.')
    if view == 'side':
        return (same + 'Turn this animal into a full-body side view: the whole body turned 90 degrees to the left, %s pointing to the '
                'left edge of the picture, the animal %s, the whole body %s, %s. The colours, markings and tail are the same as in <Picture 1> '
                'and <Picture 2>. %s' % (leading, stands.replace(' alone', ''), extent, BACKDROP, end))
    return (same + 'Turn this animal into a full-body view from directly behind: %s face the camera, the head and the body point the '
            'same way, the animal %s, the whole body %s, %s. The colours, markings and tail are the same as in <Picture 2>. %s'
            % (rear, stands.replace(' alone', ''), extent, BACKDROP, end))


def photo_prompt(subject=cast_subject.PERSON):
    """Edit a user's photo (image 1) into the clean front picture of a card."""
    if subject != cast_subject.PERSON:
        stands, extent = _ANIMAL_BODY[subject][:2]
        return ('Image 1 shows the animal. Make it a clean reference photo: one real animal that %s, facing the camera, the whole '
                'body %s, %s. Keep exactly the same animal, colours and markings as in image 1.' % (stands, extent, BACKDROP))
    return ('Image 1 shows the person. Make it a clean character reference photo: the whole body from head to '
            'feet. Turn the head and body to face us. Neutral pose with the arms relaxed, %s. Keep exactly '
            'the same person, face, hair and clothes as in image 1. Preserve all existing accessories; '
            'add no new accessories.' % BACKDROP)


def page_views(description, kind='character'):
    """What the page needs to make the pictures of a new character itself: each view's prompt and size.

    The page runs the pictures one by one so each shows when it is done; the prompts stay here, so a
    card made from a description and these pictures are made from the same words. Every row of a character names
    its `subject` (cast_subject), the page's one judgement: for an animal the rows carry the animal's own prompts and
    the pictures each view is made from (`refs`), and the page's person checks (a face to find, a back to turn) do not
    apply; for a person the front row says what to wear when the description does not (`wear`)."""
    if not isinstance(description, str) or not description.strip():
        raise ValueError('invalid_prompt')
    if kind not in ('character', 'setting', 'prop'):
        raise ValueError('invalid_request')
    card = dict(name=description.strip(), description=description.strip(), kind=kind)
    views = SETTING_VIEWS if kind == 'setting' else PROP_VIEWS if kind == 'prop' else VIEWS
    rows = [dict(view=view, prompt=view_prompt(card, view), width=SIZES[view][0],
                 height=SIZES[view][1], from_front=uses_front(view)) for view in views]
    if kind != 'character':
        return dict(views=rows)
    subject = cast_subject.subject_of(card['description'])
    dress = cast_subject.needs_everyday_clothes(card['description'])
    for row in rows:
        row['subject'] = subject
        if subject != cast_subject.PERSON:
            row['refs'] = list(ANIMAL_REFS[row['view']])
            if row['view'] == 'face':
                row['prompt_h3'] = animal_prompt(subject, card['description'], 'face', h3=True)
        elif row['view'] == 'front' and dress:
            row['wear'] = cast_subject.WEAR_SENTENCE.strip()
    return dict(views=rows, subject=subject)
