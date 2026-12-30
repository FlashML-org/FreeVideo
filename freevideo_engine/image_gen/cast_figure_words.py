"""Robots, toys and cartoon animals as eight languages and Chinese name them, for cast_subject.figure_of.

A phrase counts only when nothing is left of it but an article, colours, sizes and materials: "un oso de peluche marrón" is a toy,
"una chica con un oso de peluche" and "vestido de oso de peluche" are not. TOY is known not to be human; CARTOON is an animal drawn."""
import re

TOY, CARTOON = 'toy', 'cartoon'

# {animal} is any animal cast_subject knows; it matches one word, which is then asked about.
_TOYS = (
    # de
    r'(?:plüsch|stoff|kuschel)-?(?P<a1>\w+)', r'(?:plüsch|stoff|kuschel)tier(?:chen)?', r'teddybär(?:chen)?', r'(?:holz|stoff|lumpen|porzellan|hand)puppe', r'marionette',
    r'vogelscheuche', r'schneemann', r'(?:spielzeug|blech|haushalts|kampf|putz|service)-?roboter',
    # es, pt
    r'(?P<a2>\w+) de (?:peluche|pel[úu]cia|trapo)', r'(?:osito|ursinho) de (?:peluche|pel[úu]cia)', r'(?:muñec[oa]|bonec[oa]) de (?:nieve|neve|madera|madeira|trapo|peluche|pel[úu]cia|pano|porcelana)',
    r'espantapájaros', r'espantalho', r'(?:marioneta|marionete|fantoche)', r'(?:robot|robô) de (?:juguete|brinquedo|cocina|cozinha|limpieza|limpeza|combate)',
    # it
    r'(?P<a8>\w+) di (?:peluche|pezza|stoffa)', r'orsacchiotto(?: di peluche)?', r'pupazzo(?: di (?:neve|pezza|peluche|stoffa))?', r'(?:bambola|burattino) di (?:legno|pezza|porcellana|stoffa)',
    r'spaventapasseri', r'marionetta', r'robot (?:giocattolo|da cucina|da combattimento)',
    # fr
    r'(?P<a3>\w+) en peluche', r'nounours', r'poupée (?:en|de) (?:bois|chiffon|porcelaine|tissu)', r'épouvantail', r'bonhomme de neige', r'pantin(?: (?:en|de) bois)?',
    r'robot (?:jouet|ménager|de combat|de cuisine)',
    # id
    r'boneka (?:salju|kayu|kain|porselen|(?P<a4>\w+))', r'orang-orangan sawah', r'robot (?:mainan|perak|emas|logam|tempur|pembersih)',
    # ru, uk
    r'плюшев(?:ый|ая|ое|ий|а|е) (?:мишка|медвежонок|зайка|зайчик|ведмедик|игрушка|іграшка|(?P<a5>\w+))', r'(?:мягкая|м[’\']яка) (?:игрушка|іграшка)',
    r'(?:тряпичная|фарфоровая|деревянная|ганчіркова|порцелянова|дерев[’\']яна) (?:кукла|лялька)', r'снеговик', r'сніговик', r'(?:огородное )?пугало', r'(?:городнє )?опудало', r'марионетка', r'маріонетка',
    # tr
    r'peluş (?:oyuncak|ayıcık|(?P<a6>\w+))', r'oyuncak (?:ayıcık|robot|(?P<a7>\w+))', r'(?:tahta|ahşap|bez|porselen) (?:kukla|bebek)', r'kardan ?adam', r'(?:bostan )?korkuluğu', r'kukla',
    # en
    r'(?:wooden|knitted|porcelain|rag|cloth) (?:doll|puppet)', r'scarecrow', r'snowman',
)
_CARTOONS = (
    r'(?:cartoon|comic|zeichentrick)-?(?P<b1>\w+)', r'(?P<b2>\w+) de (?:dibujos animados|desenho animado|dessin animé|caricatura)', r'(?P<b3>\w+) (?:animad[oa]|kartun)',
    r'(?P<b6>\w+) (?:dei cartoni(?: animati)?|da cartone animato)',
    r'(?:çizgi film|karikatür) (?P<b4>\w+?)(?:s[ıiuü])?', r'мультяшн\w+ (?P<b5>\w+)',
)
_ANY = {kind: re.compile(r'(?<!\w)(?:%s)(?!\w)' % '|'.join(words), re.IGNORECASE) for kind, words in ((TOY, _TOYS), (CARTOON, _CARTOONS))}
# These say what they are without an article or a colour beside them; "Marioneta" or "Kukla" alone may be what somebody is called.
_BARE_NO = re.compile(r'(?:marionet\w*|марионетка|маріонетка|fantoche|kukla|pupazzo|orsacchiotto|pantin|nounours|scarecrow|пугало|опудало)', re.IGNORECASE)
_COLOURS = re.compile(
    r'(?:silber\w*|silbrig\w*|bunt\w*|braun\w*|plateado|plateada|dorad[oa]|argentat[oa]|dorat[oa]|marrone|azzurr[oa]|carin[oa]|simpatic[oa]|marrón|prateado|prateada|dourad[oa]|marrom|argentée?|dorée?|marron|brune?|perak|emas|cokelat|coklat|'
    r'серебрист\w+|золотист\w+|коричнев\w+|срібляст\w+|gümüş|altın|kahverengi|rengarenk|'
    r'süß\w*|lind[oa]|bonit[oa]|fof[oa]|mignonn?e?|lucu|imut|мил\w{2}|мил[аеи]й?|sevimli|şirin|tatlı)', re.IGNORECASE)
# Turkish says the looks first: "Yuvarlak kafalı, mavi gözlü gümüş bir robot".
_TR_LOOKS = re.compile(r'^(?:(?:\w+\s+){0,2}\w+l[ıiuü],?\s+)+(?=(?:\w+\s+){0,2}bir\s)', re.IGNORECASE)
_TR_END = re.compile(r'[^,;:.!?]*(?<!\w)bir\s[^,;:.!?]*')

_ZH_TOY = re.compile(r'(?:^|[个個只隻的])(?:毛绒|毛絨|布艺|布藝|填充)(?:玩具)?(?P<a>[^绒絨的，,]{1,4})$')


def named(text, plain, article, animal, person, cut):
    """TOY, CARTOON or None for what a description's subject is. The arguments are cast_subject's own patterns and its test for a person."""
    text = (text or '').strip()[:400]
    looks = _TR_LOOKS.match(text)
    if looks:
        rest = _TR_END.match(text, looks.end())
        if rest and not person(looks.group()):
            text = text[looks.end():]
    first = re.split(r'[,;:.!?()\[\]{}\n，、；：。！？（）【】]', text, maxsplit=1)[0].strip()
    zh = _ZH_TOY.search(first)
    if zh:
        return TOY if animal.search(zh['a']) and not person(first) else None
    for kind, pattern in _ANY.items():
        found = pattern.search(first)
        if not found:
            continue
        word = next((value for value in found.groupdict().values() if value), None)
        if word and not animal.search(word):
            continue
        after = first[found.end():]
        end = cut.search(after)
        if end and person(after[end.start():]):
            return None
        around = (first[:found.start()] + ' ' + (after[:end.start()] if end else after)).split()
        if all(article.match(one) or plain.match(one) or _COLOURS.fullmatch(one) for one in around):
            if not around and _BARE_NO.fullmatch(found.group()):
                return None
            return kind
    robot = re.search(r'(?<!\w)(?:robots?|roboter|robô|робот)(?!\w)', first, re.IGNORECASE)
    if robot:
        after = first[robot.end():]
        end = cut.search(after)
        around = (first[:robot.start()] + ' ' + (after[:end.start()] if end else after)).split()
        if around and all(article.match(one) or plain.match(one) or _COLOURS.fullmatch(one) for one in around) and not (end and person(after[end.start():])):
            return TOY
    return None
