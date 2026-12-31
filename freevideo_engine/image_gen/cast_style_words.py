"""Words that say a chosen animal is not to be a photograph: the style of the picture ("a cat, anime style", 水彩画风格的狐狸) or what the
animal is made of ("a wooden fox", 石狮子). Read only once somebody chose an animal (cast_subject.chosen_subject): the judgement of a
description on its own does not see them.

A style counts wherever it stands, for it speaks of the whole picture. A material counts only against the animal's own word: "a fox on
wooden steps" and "a cat with a bronze bell" stay photographs."""
import re

_STYLES = (
    r'cartoon|anime|manga|comics?(?: book)?|pixar|disney|(?:studio )?ghibli|animat(?:ion|ed)|cgi|3d|watercolou?rs?|oil[- ]paint(?:ing|ed)|ink(?: wash)?|sketch|pencil|'
    r'pixel(?:[- ]art)?|storybook|picture[- ]book|illustrat(?:ion|ed)|clay(?:mation)?|stop[- ]motion|paper[- ]?cut|origami|felt(?:ed)?|low[- ]poly|cel[- ]shaded|chibi|crayon|vector|plush(?:ie)?|lego')
_MADE = r'(?:[- ](?:animation|animated|movie|film|cartoon|render(?:ed|ing)?|painting|drawing|art|illustration))?'
_ABROAD = (
    r'dibujos? animados?|caricatura|cartoon|anime|manga|c[óo]mics?|pixar|disney|ghibli|acuarela|[óo]leo|p[íi]xel\w*|3d|ilustraci[óo]n|animaci[óo]n|'
    r'carton[ei] animat[oi]|fumett\w+|acquerell\w+|illustrazione|animazione|'
    r'desenho animado|aquarela|pintura a óleo|ilustraç[ãa]o|animaç[ãa]o|quadrinhos|dessin animé|bande dessinée|bd|aquarelle|peinture|illustration|animation|'
    r'kartun|animasi|cat air|lukisan|ilustrasi|komik|'
    r'аниме|аніме|манг\w+|мульт\w+|пикс\w+|піксар\w*|піксел\w+|дисне\w+|акварел\w+|комикс\w*|комікс\w*|3д|иллюстрац\w+|ілюстрац\w+|анимац\w+|анімац\w+|гибли|ґіблі')
_ZH_STYLES = (
    r'(?:卡通|[动動][画畫漫]|漫[画畫]|二次元|日漫|美漫|[绘繪]本|插[画畫]|水彩|水墨|油[画畫]|[国國][画畫]|素描|彩[铅鉛]|[铅鉛][笔筆]|[简簡][笔筆]|版[画畫]|像素|剪[纸紙]|折[纸紙]|摺[纸紙]|[黏粘]土|'
    r'羊毛[毡氈]|皮克斯|迪士尼|吉卜力|[宫宮]崎[骏駿]|[赛賽]璐璐|3D|三[维維]|CG|手[绘繪]|[蜡蠟][笔筆]|[国國][风風]|[涂塗][鸦鴉]|Q版|浮世[绘繪]|低多[边邊]形)(?:[画畫]|[动動][画畫]|渲染|[电電]影)?')
_STYLE = re.compile(
    r'(?<!\w)(?:(?:%(en)s)%(made)s[- ](?:styled?|look)|(?:in|as) the style of (?!.{0,40}(?:photo|documentar|national geographic|realis))\w+|'
    r'(?:estilo|stile|style|gaya|в стиле|у стилі|в стилі|стиль)\s+(?:de\s+|du\s+|una?\s+|d[’\'])?(?:%(abroad)s)|'
    r'(?:zeichentrick|cartoon|comic|anime|manga|aquarell|pixar|disney|ghibli|pixel(?:art)?|knet|3d)(?:[- ](?:film|animations?))?[- ]?(?:stil|look)|'
    r'(?:мультяшн|мультипликационн|акварельн|пиксельн|піксельн|мультиплікаційн)\w+ стил\w+|'
    r'(?:çizgi film|anime|manga|karikatür|suluboya|piksel|pixar|disney|ghibli|3d|yağlı ?boya|animasyon)\s+(?:tarz|stil)\w*)(?!\w)|'
    r'%(zh)s的?(?:[画畫]?[风風]格?|感|[质質]感|效果|[样樣]式)' % dict(en=_STYLES, made=_MADE, abroad=_ABROAD, zh=_ZH_STYLES), re.IGNORECASE)
# A piece that is nothing but the name of a kind of picture: "a red fox, watercolour", "一只狐狸，水彩画".
_ALONE = re.compile(r'(?:an? )?(?:3d|cgi)[- ](?:render(?:ed|ing)?|animation|model)|(?:an? )?(?:cartoon|anime|manga|watercolou?r|oil painting|ink wash|pixel art|claymation|chibi|low[- ]poly|'
                    r'cel[- ]shaded|pencil sketch|sketch|aquarell|acuarela|acquerello|aquarela|aquarelle|suluboya|cat air|акварель)%s|%s' % (_MADE, _ZH_STYLES), re.IGNORECASE)
# "A watercolour of a fox", "a bronze statue of a lion".
_PICTURE_OF = re.compile(r'(?:an?|the)?\s*(?:[\w-]+\s+){0,2}?(?:cartoon|watercolou?r|painting|drawing|sketch|illustration|render(?:ing)?|statue|sculpture|figurine|carving|puppet|mascot) of(?!\w)', re.IGNORECASE)
_NOT = re.compile(r'(?:不要|不是|不用|不带|不帶|[并並]非|非|别|別|(?<!\w)(?:no|not|non|without|sin|senza|sem|sans|ohne|kein\w*|nicht|tanpa|bukan|не|без))\W*(?:\w+\s+)?$', re.IGNORECASE)

# Right before the animal's word. Kinds of real animals named after a material (stone marten, glass frog, 布偶猫, 石斑鱼) are not among them.
_BEFORE = re.compile(
    r'(?<!\w)(?:(?:wooden|bronze|brass|porcelain|ceramic|clay|knitted|crocheted|origami|lego|marble|mascot|crystal|pixel[- ]art|claymation|low[- ]poly|chibi|anime|felted|cartoonish|'
    r'paper[- ]?cut|hand[- ](?:drawn|painted)|vector(?:[- ]art)?|paper(?!\s+(?:wasp|nautilus))|balloon(?!\s*fish)|stone(?!\s*(?:fish|marten|crab|loach|curlew))|'
    r'glass(?!\s*(?:frog|cat|eel|shrimp|squid|octopus|lizard|fish|snail)))\s+(?:(?:carved|little|small|big|old|toy|painted)\s+)*|gezeichnet\w*\s+|'
    r'(?:деревянн|каменн|бронзов|фарфоров|бумажн|дерев[’\']ян|кам[’\']ян|порцелянов|паперов|нарисованн|намальован)\w+\s+|(?:ahşap|tahta|taş|bronz|porselen|kağıt)\s+(?:oyma\s+)?)|'
    r'(?:(?:木[头頭]|木偶|木[制製]|石[头頭]?(?!雕)|[陶瓷]+|青?[铜銅]|[黄黃][铜銅]|[黏粘]土|[针針][织織]|毛[线線]|[气氣]球|[乐樂]高|[积積]木|折[纸紙]|摺[纸紙]|剪[纸紙]|羊毛[毡氈]|吉祥物|'
    r'玻璃(?![猫貓蛙鱼魚虾蝦])|水晶(?![虾蝦鱼魚]))(?:做的|[制製]的|[织織]的|[制製]|[风風]格的)?|玻璃(?:做|[制製])的|'
    r'(?<![玩抱拿看咬])(?:木雕|石雕|玉雕|冰雕|根雕|泥塑)的?|%s)小?' % _ZH_STYLES, re.IGNORECASE)
_STUFF = (r'(?:wood|stone|clay|glass|paper|bronze|brass|porcelain|yarn|wool|metal|ice|felt|marble|crystal|madera|piedra|bronce|porcelana|papel|barro|madeira|pedra|bois|pierre|porcelaine|'
          r'papier|legno|pietra|bronzo|porcellana|carta|argilla|vetro|cristallo|holz|stein|porzellan|kayu|kertas)')
_AFTER = re.compile(
    r'\w*\s+(?:(?:de|en|aus|di|dari|(?:carved|made|sculpted|folded)\s+(?:out\s+)?(?:of|from|in))\s+' + _STUFF + r'|drawn\s+(?:in|by|with)|dessinée?|dibujad[oa]|disegnat[oa]|dipint[oa]|desenhad[oa]|'
    r'kayu|perunggu|porselen|kertas|(?:statue|sculpture|figurine|mascot|puppet))(?!\w)|(?:木雕|石雕|玉雕|冰雕|雕像|雕塑|吉祥物)', re.IGNORECASE)
# German makes one word of it: Holzpferd (but not Steinbock, a real animal).
_ONE_WORD = re.compile(r'(?<!\w)(?:holz(?!bock)|stein(?!(?:marder|adler|b[oö]ck|kauz|käuz|huhn|hühn|schaf))|bronze|porzellan|papier)-?(\w+)', re.IGNORECASE)
_PIECE = re.compile(r'[,;:.!?()\[\]{}\n，、；：。！？（）【】]')


def drawn(text, animals):
    """Whether these words of a chosen animal ask for a drawn or a made one. `animals` are cast_subject's own patterns of
    the animals' words."""
    text = (text or '').strip()[:400]
    if any(not _NOT.search(text[max(0, found.start() - 24):found.start()]) for found in _STYLE.finditer(text)):
        return True
    pieces = [piece.strip() for piece in _PIECE.split(text) if piece.strip()]
    if any(_ALONE.fullmatch(piece) for piece in pieces) or pieces and _PICTURE_OF.match(pieces[0]):
        return True
    # Every animal of the first phrase is a made one: "a dog beside a wooden horse" and 石狮子旁边的狗 are about a real dog.
    piece = pieces[0] if pieces else ''
    words = [word for word in _ONE_WORD.finditer(piece) if any(animal.match(word[1]) for animal in animals)]
    ends = {found.end() for found in _BEFORE.finditer(piece)}
    named = [found for animal in animals for found in animal.finditer(piece) if not piece.startswith(('羊毛毡', '羊毛氈'), found.start()) and not any(word.start() <= found.start() < word.end() for word in words)]
    return bool(words or named) and all(any(at in ends for at in range(found.start(), found.end())) or _AFTER.match(piece, found.end()) for found in named)
