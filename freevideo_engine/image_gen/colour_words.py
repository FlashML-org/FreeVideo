"""Words the picture model misreads, written out in the copy of the prompt it is given (never in what is kept or shown).

H3 Image does not read a bare 黄 before a thing as its colour: 穿黄雨衣 / 黄裙子 / 黄毛衣 came out yellow 0 of 4 times
each, 穿黄色雨衣 4 of 4, at the same seeds. Bare 红, 蓝 and 绿 came out right and are left alone. Only 黄 right before one
of the things below is written out, so 黄瓜, 黄河, 黄昏 and a person called 黄 stay as they are."""
import re

_THINGS = ('雨衣|雨靴|雨鞋|雨伞|雨披|外套|大衣|风衣|夹克|卫衣|毛衣|衬衫|衬衣|[Tt]恤|短袖|长袖|背心|马甲|裙子|连衣裙|长裙|短裙|半身裙|裤子|长裤|短裤|'
           '上衣|西装|制服|球衣|运动服|羽绒服|棉袄|棉衣|长袍|袍子|旗袍|汉服|衣服|衣裳|帽子|头盔|安全帽|围巾|丝巾|手套|鞋子|球鞋|靴子|袜子|领带|领结|背包|书包|手提包|'
           '气球|汽车|出租车|跑车|自行车|沙发|窗帘|墙壁|大门|房子|花朵|小花|头发')
# Before 黄 these make it a name (老黄的帽子, 小黄书包): left as typed.
_YELLOW = re.compile(r'(?<![老小阿姓大])黄(?=(?:的)?(?:%s))' % _THINGS)
# Words in quotes or title marks are to be drawn as they are (a sign that says 黄房子): never written out.
_QUOTED = re.compile(r'(“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|‘[^’]*’|"[^"]*"|\'[^\']*\')')


def spelled(prompt):
    """The prompt as the picture model should read it."""
    # The quoted pieces are the odd ones of the split.
    return ''.join(piece if odd % 2 else _YELLOW.sub('黄色', piece) for odd, piece in enumerate(_QUOTED.split(prompt)))
