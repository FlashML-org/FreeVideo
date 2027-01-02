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
    return 'bare eyes, no glasses'


def size(view):
    return SIZES[view]


def uses_front(view):
    """Whether the view is an edit of the card's front picture (false for the front itself and for scenes)."""
    return view in _VIEW_TEXT


def _who(card):
    return (card.get('description') or card['name']).strip().rstrip('.')


def view_prompt(card, view, *, one_picture=False):
    """The prompt for one view of a card (a dict with name, description, kind, and `subject` when somebody chose what it is)."""
    who = _who(card)
    if card.get('kind') == 'setting':
        # The time, weather, light and colour the description gives are the point of a scene: only the people and text are barred.
        return '%s. A wide view of the place, no people, sharp focus, no text.' % who
    if card.get('kind') == 'prop':
        return ('%s. The single object alone, centred, in front of a plain light grey backdrop, even soft light, '
                'sharp focus, no people, no text.' % who)
    subject = cast_subject.chosen_subject(card.get('description') or '', card.get('subject'))
    if subject == cast_subject.FIGURE:
        if view not in VIEWS:
            raise ValueError('unknown view')
        # Chosen as an animal, and its words alone are not a figure's ("a cat, anime style"): the prompt keeps the animal's own body.
        kind = (cast_subject.animal_kind(card['description']) if card.get('subject') == cast_subject.ANIMAL
                and not cast_subject.figure_of(card['description']) else None)
        return figure_prompt(card['description'], who, view, one_picture=one_picture, animal=kind)
    if subject != cast_subject.PERSON:
        if view not in VIEWS:
            raise ValueError('unknown view')
        return animal_prompt(subject, who, view, one_picture=one_picture)
    if view == 'front':
        # A person drawn from a description that names no clothes is told to keep the clothes the description gives, or else to
        # wear the outfit of their profession or role (everyday clothes when there is none), so no picture of a person is bare;
        # the other views keep the front's clothes. The sentence agrees with any clothes the words name, so none are looked for.
        wear = cast_subject.WEAR_SENTENCE if cast_subject.needs_everyday_clothes(card.get('description') or card.get('name') or '', card.get('subject')) else ''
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
# swims; any other animal keeps the pose of its kind. None of them has arms, shoulders, hands or clothes, and the words never say "person". Each view keeps the colours
# and markings of the front (face and front are the pictures the edit sees, numbered as the dialog numbers them).
_ANIMAL_BODY = {
    cast_subject.ANIMAL: ('stands alone on all four legs in a natural animal pose', 'from the ears to the paws and the tail',
                          'the nose, chest and front paws', 'the back of the head, the ears, the back, the hind legs and the tail'),
    cast_subject.BIRD: ('perches alone on two legs, the wings folded, in a natural bird pose', 'from the beak to the feet and the tail feathers',
                        'the beak, chest and feet', 'the back of the head, the folded wings, the back and the tail feathers'),
    cast_subject.FISH: ('swims alone, the fins spread, in a natural swimming pose', 'from the mouth to the tail fin',
                        'the mouth and the head', 'the back, the dorsal fin and the tail fin'),
    # Any other animal (a snake, a butterfly, an octopus): nothing is said of parts it may not have.
    cast_subject.CREATURE: ('is shown alone in a pose natural for its kind', 'in the frame',
                            'the head', 'the back of the head and the back of the body'),
}
ANIMAL_REFS = {'front': [], 'face': ['front'], 'side': ['face', 'front'], 'back': ['face', 'front']}


def animal_prompt(subject, who, view, *, h3=False, one_picture=False):
    """The prompt for one view of an animal card. The close-up comes in two languages, as the person's does: Chinese for
    H3 Image, English for Qwen-Image; the numbered pictures are the close-up (1) and the front (2), or with `one_picture` the
    front alone (1): the words name only pictures that are sent."""
    stands, extent, leading, rear = _ANIMAL_BODY[subject]
    end = 'A real photograph of one animal, sharp focus.'
    if view == 'front':
        return ('%s. One real animal %s, facing the camera, the whole body %s, %s. %s' % (who, stands, extent, BACKDROP, end))
    same = ('<Picture 1> is the full-body front view of this animal. ' if one_picture else
            '<Picture 1> is a close-up of this animal\'s head and <Picture 2> is the full-body front view of the same animal. ')
    both, front = ('<Picture 1>',) * 2 if one_picture else ('<Picture 1> and <Picture 2>', '<Picture 2>')
    if view == 'face':
        if h3:
            return ('把<Picture 1>中的动物改成同一只动物的近景正面特写：画面从头顶到嘴部，再带一点胸口，动物正对镜头，眼睛平视镜头。'
                    '毛色或羽毛、花纹、脸型、眼睛、鼻子或喙、耳朵都与<Picture 1>一致。背景是干净的浅灰色，细节清晰，真实照片。')
        return ('Image 1 shows the animal. A tight close-up portrait of this animal: the whole head fills most of the picture, '
                'facing the camera at eye level; the fur or feathers, the markings, the eyes, the nose or beak and the ears match '
                'image 1. On a plain light grey studio backdrop with soft even light, sharp focus. One picture of one animal.')
    if view == 'side':
        return (same + 'Turn this animal into a full-body side view: the whole body turned 90 degrees to the left, %s pointing to the '
                'left edge of the picture, the animal %s, the whole body %s, %s. The colours, markings and tail are the same as in '
                '%s. %s' % (leading, stands.replace(' alone', ''), extent, BACKDROP, both, end))
    return (same + 'Turn this animal into a full-body view from directly behind: %s face the camera, the head and the body point the '
            'same way, the animal %s, the whole body %s, %s. The colours, markings and tail are the same as in %s. %s'
            % (rear, stands.replace(' alone', ''), extent, BACKDROP, front, end))


# A figure that is neither a person nor a real animal (a robot, a toy, a cartoon, an object with arms and legs). Nothing is said of a
# face, hair, skin or shoulders, which make a person of it, nor of a photograph: the description says the style. Parts it may not have
# (a screen, markings, accessories) are not listed either: the model draws what is listed.
_NOT_A_PERSON = ('It is not a human being: all of it is made of what the description says, with no human skin or hair, and it wears nothing the '
                 'description does not name. ')
_LIKE_THE_ANIMAL = ('It is built like the animal it is named after, in one piece: that animal\'s own body, standing on its own feet, with no human torso, '
                    'arms or hands. ')
_NO_LEGS = ('It moves on what the description says in place of legs: its body sits right on that, with no legs and no feet. ')
_OWN_BODY = ('It is a character of an animated film made of the very thing or animal the description names: that one shape is its head and its body '
             'at once, the face is on the front of it, and any arms and legs are small and come straight out of it, in its own material and '
             'colours. There is no human body under it, no human skin, and it wears nothing the description does not name. ')
_IF_A_PERSON = ('If it looks like a person, it wears the clothes the description gives, or a complete outfit that suits it; if it is a thing or an animal, '
                'that is the whole of its body, with no human body, and it wears nothing the description does not name. ')


def figure_prompt(description, who, view, *, h3=False, one_picture=False, animal=None):
    """The prompt for one view of a figure; the languages and the numbered pictures are those of animal_prompt. `animal` is the kind of
    animal somebody said a drawn or a carved one is."""
    end = 'The style of the picture is the same as in %s. One picture of one character, sharp focus.'
    if view == 'front':
        build = (dict(animal=_LIKE_THE_ANIMAL, wheels=_NO_LEGS).get(cast_subject.build_of(description), '') if not animal else
                 _LIKE_THE_ANIMAL if animal in (cast_subject.ANIMAL, cast_subject.BIRD) else '')
        return ('%s. %sThis one character is alone in a neutral pose and faces the viewer, the whole of it from the top to the very bottom in the '
                'frame, %s. One picture of one character.'
                % (who, _IF_A_PERSON if not animal and cast_subject.may_look_human(description) else
                   _OWN_BODY if cast_subject.figure_of(description) == cast_subject.THING else _NOT_A_PERSON + build, BACKDROP))
    if view == 'face':
        if h3:
            return ('把<Picture 1>中的角色改成同一个角色的头部近景正面特写：头部占满画面的大部分，正对画面，与视线平齐。'
                    '头部的形状、材质、颜色和表情都与<Picture 1>一致，不增加也不减少任何东西，画面风格也与<Picture 1>一致。背景是干净的浅灰色，细节清晰。')
        return ('Image 1 shows the character. A tight close-up of the head of this character: the head fills most of the picture, facing the '
                'viewer at eye level; its shape, material, colours and expression match image 1, with nothing added or taken away, and the style of '
                'the picture is the same as image 1. On a plain light grey studio backdrop with soft even light, sharp focus. One picture of '
                'one character.')
    same = ('<Picture 1> is the full-body front view of this character. ' if one_picture else
            '<Picture 1> is a close-up of the head of this character and <Picture 2> is the full-body front view of the same character. ')
    front = '<Picture 1>' if one_picture else '<Picture 2>'
    keep = ('The whole of it from the top to the very bottom is in the frame, %s. Its build, proportions, materials, colours and everything it '
            'wears or carries are the same as in %s, with nothing added or taken away. ' % (BACKDROP, front)) + end % front
    if view == 'side':
        return same + ('Turn this character into a full-body side view: the head and the whole body turned 90 degrees to the left, its front pointing '
                       'to the left edge of the picture. ') + keep
    return same + ('Turn this character into a full-body view from directly behind: the back of the head and the back of the body face the viewer, '
                   'the head and the body point the same way; its face, its chest and what is on them cannot be seen. ') + keep


_GIVEN_STAYS = ('Everything else is exactly as in <Picture 1>: the very same individual with the same shapes, proportions, colours, materials and accessories. '
                'It is the same kind of picture as <Picture 1>, with the same surfaces, the same texture and the same fineness of detail. '
                'One picture of this one character.')
_GIVEN = dict(
    face=("Change the view of <Picture 1>: move in on the character's head until it fills most of the picture, with the neck and the tops of the "
          'shoulders, if it has them, below, and turn it to face the viewer straight on at eye level, with the expression it has in <Picture 1>, all of its '
          'head in the picture from its very top. Put a plain light grey background behind it.'),
    front=('Change the view of <Picture 1>: show the whole character from the front, from its very top down to the ground it stands on, with some empty '
           'space above and below. Where <Picture 1> cuts it off, it goes on from there until all of it is in the picture; where it is whole already, '
           'nothing is added. It stands straight in a calm, neutral pose, the way its kind stands, and faces the viewer. Put a plain '
           'light grey background behind it.'),
    side=('Change the view of <Picture 1>: show the whole character exactly from its side, the head and the whole body turned 90 degrees to the left, its '
          'front pointing to the left edge of the picture, from its very top down to the ground it stands on, in the same calm pose. The background is plain '
          'light grey.'),
    back=('Change the view of <Picture 1>: show the whole character from directly behind, the back of the head and the back of the body towards the viewer '
          'and its face out of sight, from its very top down to the ground it stands on, in the same calm pose. The background is plain light grey.'))


def given_prompt(view):
    """One view of a character somebody gave a picture of: the front is made from that picture, the others from the front. Whatever it is, a photo or
    a drawing, a person or a toy, it stays that; the sentences are the page's (app/src/studio/cast/words.ts), for one picture."""
    if view not in VIEWS:
        raise ValueError('unknown view')
    return '%s %s' % (_GIVEN[view], _GIVEN_STAYS)


def page_views(description, kind='character', subject=None):
    """What the page needs to make the pictures of a new character itself: each view's prompt and size.

    The page runs the pictures one by one so each shows when it is done; the prompts stay here, so a
    card made from a description and these pictures are made from the same words. Every row of a character names
    its `subject` (cast_subject), the page's one judgement: for an animal or a figure the rows carry its own prompts and
    the pictures each view is made from (`refs`), and the page's person checks (a face to find, a back to turn) do not
    apply; for a person the front row says what to wear when the description does not (`wear`). `subject` is the person's
    own choice (cast_subject.CHOICES): it stands instead of the judgement."""
    if not isinstance(description, str) or not description.strip():
        raise ValueError('invalid_prompt')
    if kind not in ('character', 'setting', 'prop') or subject not in (None, *cast_subject.CHOICES):
        raise ValueError('invalid_request')
    choice = subject
    card = dict(name=description.strip(), description=description.strip(), kind=kind, subject=choice)
    views = SETTING_VIEWS if kind == 'setting' else PROP_VIEWS if kind == 'prop' else VIEWS
    rows = [dict(view=view, prompt=view_prompt(card, view), width=SIZES[view][0],
                 height=SIZES[view][1], from_front=uses_front(view)) for view in views]
    if kind != 'character':
        return dict(views=rows)
    subject = cast_subject.chosen_subject(card['description'], choice)
    dress = cast_subject.needs_everyday_clothes(card['description'], choice)
    for row in rows:
        row['subject'] = subject
        if subject != cast_subject.PERSON:
            row['refs'] = list(ANIMAL_REFS[row['view']])
            if row['view'] == 'face':
                row['prompt_h3'] = (figure_prompt(card['description'], card['description'], 'face', h3=True) if subject == cast_subject.FIGURE else
                                    animal_prompt(subject, card['description'], 'face', h3=True))
        elif row['view'] == 'front' and dress:
            row['wear'] = cast_subject.WEAR_SENTENCE.strip()
    return dict(views=rows, subject=subject)
