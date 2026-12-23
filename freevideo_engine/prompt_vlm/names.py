"""Chinese names a small model translates wrongly or not at all, with the English a rewrite must use.

The prompt model writes about one in five such names as something else (柴犬 as a Chow Chow), whichever way it is asked. A
rewrite is shown the names found in the user's scene and checked for them afterwards. One name per entry: Chinese, a space,
English. What stands in brackets explains the name to the model and is not looked for; after a slash come other words that are
right as well. Only names that mean one thing belong here."""
import re
import unicodedata

TABLE = """
龙猫 chinchilla (a small round grey pet with a bushy tail)/Totoro|黄山羊 tan goat/tawny goat/yellow goat/yellowish goat/golden goat/brown goat
柴犬 Shiba Inu|秋田犬 Akita|柯基 Corgi|金毛犬 Golden Retriever|金毛寻回犬 Golden Retriever|金毛 Golden Retriever/retriever|拉布拉多 Labrador Retriever|边牧 Border Collie|边境牧羊犬 Border Collie|德牧 German Shepherd|德国牧羊犬 German Shepherd|哈士奇 Siberian Husky|阿拉斯加犬 Alaskan Malamute|萨摩耶 Samoyed|雪纳瑞 Schnauzer|比熊 Bichon Frise|泰迪犬 toy Poodle|贵宾犬 Poodle|法斗 French Bulldog|法国斗牛犬 French Bulldog|英国斗牛犬 English Bulldog|巴哥犬 Pug|八哥犬 Pug|吉娃娃 Chihuahua|博美犬 Pomeranian|博美 Pomeranian|腊肠犬 Dachshund|比格犬 Beagle|杜宾犬 Doberman|杜宾 Doberman|罗威纳 Rottweiler|斑点狗 Dalmatian|大麦町 Dalmatian|松狮 Chow Chow|西施犬 Shih Tzu|约克夏 Yorkshire Terrier|马尔济斯 Maltese dog|京巴 Pekingese|北京犬 Pekingese|沙皮狗 Shar Pei|沙皮犬 Shar Pei|藏獒 Tibetan Mastiff|灵缇 Greyhound|惠比特犬 Whippet|喜乐蒂 Shetland Sheepdog|苏格兰牧羊犬 Rough Collie|古牧 Old English Sheepdog|大白熊犬 Great Pyrenees|伯恩山犬 Bernese Mountain Dog|圣伯纳 Saint Bernard|大丹犬 Great Dane|可卡犬 Cocker Spaniel|柴柴 Shiba Inu|中华田园犬 Chinese village dog (a short-haired yellow or brown mixed-breed dog)/rural dog/native dog/Chinese field dog/village dog/mixed-breed dog/mutt|田园犬 Chinese village dog (a short-haired yellow or brown mixed-breed dog)/village dog/mixed-breed dog/mutt|土狗 Chinese village dog (a short-haired yellow or brown mixed-breed dog)/village dog/mixed-breed dog/mutt|大黄狗 big yellow dog|小黄狗 little yellow dog
布偶猫 Ragdoll cat|英短蓝猫 blue British Shorthair cat|英短 British Shorthair cat|英国短毛猫 British Shorthair cat|蓝猫 blue-gray British Shorthair cat/grey cat/gray cat|美短 American Shorthair cat|美国短毛猫 American Shorthair cat|缅因猫 Maine Coon cat|暹罗猫 Siamese cat|波斯猫 Persian cat|异国短毛猫 Exotic Shorthair cat|无毛猫 Sphynx cat|斯芬克斯猫 Sphynx cat|折耳猫 Scottish Fold cat|金渐层 golden British Shorthair cat|银渐层 silver British Shorthair cat|孟加拉豹猫 Bengal cat|豹猫 leopard cat|狸花猫 brown tabby cat|三花猫 calico cat|橘猫 orange tabby cat/ginger cat|大橘 orange tabby cat|奶牛猫 black and white cat|玳瑁猫 tortoiseshell cat|临清狮子猫 Chinese white long-haired cat|狮子猫 Chinese white long-haired cat|挪威森林猫 Norwegian Forest cat|德文卷毛猫 Devon Rex cat|曼基康 Munchkin cat|矮脚猫 Munchkin cat|兔狲 Pallas's cat|猞猁 lynx
小熊猫 red panda|大熊猫 giant panda/panda|熊猫 giant panda/panda|水獭 otter|海獭 sea otter|海狸 beaver|河狸 beaver|水豚 capybara|卡皮巴拉 capybara|土拨鼠 marmot/groundhog/prairie dog|旱獭 marmot/groundhog|穿山甲 pangolin|刺猬 hedgehog|豪猪 porcupine|仓鼠 hamster|金丝熊 golden hamster|荷兰猪 guinea pig|豚鼠 guinea pig|花栗鼠 chipmunk|松鼠 squirrel|鼯鼠 flying squirrel|蜜袋鼯 sugar glider|黄鼠狼 weasel|黄鼬 weasel|雪貂 ferret|獾 badger|蜜獾 honey badger|浣熊 raccoon|貉 raccoon dog|貉子 raccoon dog|赤狐 red fox|北极狐 Arctic fox|藏狐 Tibetan fox|耳廓狐 fennec fox|梅花鹿 sika deer|麋鹿 Père David's deer|驯鹿 reindeer|驼鹿 moose|獐子 water deer|藏羚羊 Tibetan antelope|羚羊 antelope|牦牛 yak|水牛 water buffalo|羊驼 alpaca|骆驼 camel|毛驴 donkey|骡子 mule|野猪 wild boar|金丝猴 golden snub-nosed monkey|猕猴 macaque|长臂猿 gibbon|狒狒 baboon|树懒 sloth|考拉 koala|袋鼠 kangaroo|鸭嘴兽 platypus|食蚁兽 anteater|犰狳 armadillo|雪豹 snow leopard|云豹 clouded leopard|猎豹 cheetah|美洲豹 jaguar|东北虎 Siberian tiger|鬣狗 hyena|白鳍豚 baiji (a white river dolphin)|江豚 finless porpoise|虎鲸 orca|座头鲸 humpback whale|白鲸 beluga whale|海豹 seal|海狮 sea lion|海象 walrus|儒艮 dugong|海牛 manatee
丹顶鹤 red-crowned crane|仙鹤 red-crowned crane|朱鹮 crested ibis|白鹭 egret|苍鹭 grey heron|翠鸟 kingfisher|喜鹊 magpie|乌鸦 crow|麻雀 sparrow|燕子 swallow (the bird)|戴胜 hoopoe|鸬鹚 cormorant|鸳鸯 mandarin duck|绿头鸭 mallard duck|柯尔鸭 call duck|大雁 wild goose|天鹅 swan|信天翁 albatross|海鸥 seagull/gull|鹈鹕 pelican|火烈鸟 flamingo|猫头鹰 owl|雪鸮 snowy owl|老鹰 eagle/hawk|金雕 golden eagle|游隼 peregrine falcon|秃鹫 vulture|虎皮鹦鹉 budgerigar|玄凤鹦鹉 cockatiel|玄凤 cockatiel|金刚鹦鹉 macaw|鹦鹉螺 nautilus|鹦鹉 parrot|八哥鸟 crested myna|文鸟 Java sparrow|蜂鸟 hummingbird|啄木鸟 woodpecker|孔雀 peacock|锦鸡 golden pheasant|芦丁鸡 king quail|帝企鹅 emperor penguin
娃娃鱼 Chinese giant salamander|蝾螈 newt|六角恐龙 axolotl|蜥蜴 lizard|壁虎 gecko|守宫 gecko|变色龙 chameleon|鬃狮蜥 bearded dragon|陆龟 tortoise|海龟 sea turtle|锦鲤 koi carp|金鱼 goldfish|小丑鱼 clownfish|河豚 pufferfish|海马 seahorse|水母 jellyfish|章鱼 octopus|鱿鱼 squid|墨鱼 cuttlefish|寄居蟹 hermit crab|小龙虾 crayfish|皮皮虾 mantis shrimp|大闸蟹 Chinese mitten crab|蝠鲼 manta ray|魔鬼鱼 manta ray|萤火虫 firefly/fireflies|蜻蜓 dragonfly|螳螂 praying mantis|蝉 cicada|貂蝉 Diaochan (a legendary beauty)|蛐蛐 cricket (the insect)|蟋蟀 cricket (the insect)|蚂蚱 grasshopper|瓢虫 ladybug|独角仙 rhinoceros beetle|蜈蚣 centipede
馄饨 wontons|云吞 wontons|饺子 dumplings/jiaozi|水饺 boiled dumplings|锅贴 pan-fried dumplings|小笼包 xiaolongbao (steamed soup dumplings)|灌汤包 soup dumplings|生煎包 pan-fried pork buns|生煎 pan-fried pork buns|包子 steamed stuffed buns|馒头 plain steamed buns|花卷 steamed twisted rolls|烧麦 shumai (open-topped steamed dumplings)|粽子 zongzi (sticky rice wrapped in bamboo leaves)|汤圆 tangyuan (round sticky rice balls in soup)|元宵节 Lantern Festival|元宵 tangyuan (round sticky rice balls in soup)|年糕 rice cake|糍粑 glutinous rice cake|青团 green rice balls|月饼 mooncake|油条 youtiao (long golden fried dough sticks)|豆浆 soy milk|豆腐脑 soft tofu pudding|煎饼果子 jianbing (a folded Chinese crepe)/pancake/crepe|煎饼 jianbing (a folded Chinese crepe)/pancake/crepe|葱油饼 scallion pancake|肉夹馍 roujiamo (a flatbread filled with chopped meat)|手抓饼 flaky flatbread|烧饼 sesame flatbread|锅盔 crispy flatbread|驴打滚 sticky rice rolls dusted with soybean flour|糖葫芦 tanghulu (candied hawthorn berries on a stick)|冰糖葫芦 tanghulu (candied hawthorn berries on a stick)/candied hawthorn/candied haw|糖画 sugar painting|棉花糖 cotton candy|麻花 fried dough twist|桂花糕 osmanthus cake|绿豆糕 mung bean cake|凤梨酥 pineapple cake|蛋黄酥 egg yolk pastry|双皮奶 double-skin milk pudding|珍珠奶茶 bubble tea|奶茶 milk tea|酸梅汤 sour plum drink|螺蛳粉 luosifen (river snail rice noodles in red chili broth)|酸辣粉 hot and sour glass noodles|热干面 hot dry noodles with sesame paste|炸酱面 zhajiangmian (noodles with dark soybean paste)|担担面 dandan noodles|牛肉面 beef noodle soup|兰州拉面 Lanzhou beef noodle soup|刀削面 knife-cut noodles|拉面 hand-pulled noodles|凉皮 cold skin noodles|米线 rice noodles|过桥米线 crossing-the-bridge rice noodles|肠粉 steamed rice noodle rolls|河粉 wide rice noodles|麻辣烫 malatang (a spicy hot pot in a bowl)|火锅 hot pot|鸳鸯锅 split hot pot|羊肉串 lamb skewers|烤串 grilled skewers|臭豆腐 stinky tofu|麻婆豆腐 mapo tofu|宫保鸡丁 kung pao chicken|北京烤鸭 Peking duck|烤鸭 Peking duck|叉烧 char siu (barbecued pork)|红烧肉 braised pork belly|东坡肉 Dongpo pork (a braised pork belly cube)|回锅肉 twice-cooked pork|糖醋排骨 sweet and sour spare ribs|番茄炒蛋 scrambled eggs with tomatoes|西红柿炒鸡蛋 scrambled eggs with tomatoes|皮蛋 century egg|茶叶蛋 tea egg|佛跳墙 Buddha Jumps Over the Wall soup|白切鸡 white-cut chicken|叫花鸡 beggar's chicken|烤红薯 roasted sweet potato|红薯 sweet potato/yam|糖炒栗子 roasted chestnuts|南瓜子 pumpkin seeds|西瓜子 watermelon seeds|瓜子 sunflower seeds|葵花籽 sunflower seeds|花生 peanuts|辣条 spicy gluten strips|寿司 sushi|章鱼小丸子 takoyaki|关东煮 oden|鲷鱼烧 taiyaki|荔枝 lychee|龙眼 longan|枇杷 loquat|杨梅 Chinese bayberry|山楂 hawthorn berries|柿子 persimmon|柚子 pomelo|榴莲 durian|山竹 mangosteen|火龙果 dragon fruit|百香果 passion fruit|菠萝蜜 jackfruit|莲藕 lotus root|莲蓬 lotus seed pod|竹笋 bamboo shoots|冬瓜 winter melon|苦瓜 bitter melon|丝瓜 loofah
汉服 hanfu|旗袍 qipao/cheongsam|马面裙 mamianqun (a pleated Ming-style wrap skirt)|唐装 Tang suit|中山装 Zhongshan suit|长衫 changshan (a long Chinese gown)|马褂 magua (a Chinese riding jacket)|肚兜 dudou (a traditional Chinese bodice)|虎头帽 tiger-head hat|虎头鞋 tiger-head shoes|绣花鞋 embroidered shoes|凤冠霞帔 phoenix crown and embroidered red wedding robe|凤冠 phoenix crown|披帛 long silk shawl|襦裙 ruqun (a high-waisted hanfu skirt and blouse)|蓑衣 straw rain cape|斗笠 conical bamboo hat|军大衣 long padded army greatcoat|棉袄 padded cotton jacket|羽绒服 down jacket|冲锋衣 hooded waterproof shell jacket|校服 school uniform|藏袍 Tibetan robe|蒙古袍 Mongolian robe|和服 kimono|浴衣 yukata|韩服 hanbok|油纸伞 oil-paper umbrella/paper umbrella/parasol|团扇 round silk fan|折扇 folding fan|发簪 hairpin|步摇 dangling hairpin|银项圈 silver neck ring
二胡 erhu (a two-stringed Chinese fiddle)|京胡 jinghu (a small Chinese fiddle)|马头琴 morin khuur (a horse-head fiddle)/horse-head|古筝 guzheng (a long Chinese zither with many strings and bridges)|古琴 guqin (a seven-stringed Chinese zither)|琵琶 pipa (a pear-shaped Chinese lute)|三弦 sanxian (a three-stringed Chinese lute)|扬琴 yangqin (a Chinese hammered dulcimer)|唢呐 suona (a Chinese horn with a wide brass bell)|葫芦丝 hulusi (a gourd flute)|笛子 bamboo flute|竹笛 bamboo flute|洞箫 xiao (an end-blown bamboo flute)|埙 xun (a clay ocarina)|编钟 bianzhong (a set of bronze bells)|铜锣 gong|大鼓 large drum|腰鼓 waist drum|快板 kuaiban (bamboo clappers)|手风琴 accordion|口琴 harmonica|尤克里里 ukulele|冬不拉 dombra|手碟 handpan|萨克斯 saxophone|大提琴 cello|中提琴 viola|小提琴 violin|单簧管 clarinet|双簧管 oboe|长号 trombone|圆号 French horn|架子鼓 drum kit
三轮车 three-wheeled cargo tricycle/trike|黄包车 pulled rickshaw|人力车 pulled rickshaw|电瓶车 electric scooter/e-bike/electric bike/e-scooter|共享单车 shared bicycle|平衡车 self-balancing scooter|滑板车 kick scooter|高铁站 high-speed railway station|高铁 high-speed train/bullet train|复兴号 Fuxing high-speed train|绿皮火车 old green passenger train/old green train|磁悬浮 maglev train|有轨电车 tram|地铁站 subway station|地铁 subway train/metro/subway|拖拉机 tractor|挖掘机 excavator|挖土机 excavator|推土机 bulldozer|压路机 road roller|起重机 construction crane|叉车 forklift|铲车 wheel loader|消防车 fire engine|救护车 ambulance|洒水车 street-sprinkler truck|房车 motorhome|皮卡 pickup truck|皮卡丘 Pikachu|马车 horse-drawn carriage|牛车 ox cart|花轿 bridal sedan chair|轿子 sedan chair|乌篷船 wupeng boat (a small wooden boat with a black arched canopy)|画舫 painted pleasure boat|龙舟 dragon boat|竹筏 bamboo raft|皮划艇 kayak|帆船 sailboat/sailing boat/sailing ship|游轮 cruise ship|渔船 fishing boat|航母 aircraft carrier|热气球 hot air balloon|滑翔伞 paraglider|无人机 drone|直升机 helicopter|歼击机 fighter jet|战斗机 fighter jet
故宫 Forbidden City|紫禁城 Forbidden City|天安门 Tiananmen Gate|天坛 Temple of Heaven|颐和园 Summer Palace|圆明园 Old Summer Palace ruins|长城 Great Wall|鸟巢体育场 Beijing National Stadium|水立方 Water Cube|胡同 hutong (a narrow old Beijing alley)/alley/alleyway/lane|四合院 siheyuan (a Beijing courtyard house)|东方明珠 Oriental Pearl Tower|外滩 the Bund|陆家嘴 Lujiazui skyline|弄堂 longtang (an old Shanghai lane)/alley/alleyway/lane|西湖 West Lake|雷峰塔 Leifeng Pagoda|断桥 Broken Bridge|兵马俑 Terracotta Army|大雁塔 Giant Wild Goose Pagoda|西安城墙 Xi'an city wall|大唐不夜城 Grand Tang Mall|布达拉宫 Potala Palace|莫高窟 Mogao Caves|鸣沙山 Mingsha sand dunes|月牙泉 Crescent Lake|乐山大佛 Leshan Giant Buddha|宽窄巷子 Kuanzhai Alley|洪崖洞 Hongyadong stilt buildings|黄鹤楼 Yellow Crane Tower|黄山 Mount Huangshan|迎客松 Welcoming Pine|泰山 Mount Tai|华山 Mount Hua|峨眉山 Mount Emei|武当山 Wudang Mountains|张家界 Zhangjiajie sandstone pillars|九寨沟 Jiuzhaigou turquoise lakes|桂林山水 karst hills of Guilin|漓江 Li River|梯田 terraced fields|土楼 tulou (a round earthen Hakka house)|吊脚楼 stilt houses|窑洞 yaodong (a cave dwelling)|蒙古包 yurt|水乡 water town|青海湖 Qinghai Lake|茶卡盐湖 Chaka Salt Lake|洱海 Erhai Lake|玉龙雪山 Jade Dragon Snow Mountain|珠穆朗玛峰 Mount Everest|珠峰 Mount Everest|维多利亚港 Victoria Harbour|小蛮腰 Canton Tower|广州塔 Canton Tower|富士山 Mount Fuji|浅草寺 Senso-ji Temple|伏见稻荷大社 Fushimi Inari Shrine|鸟居 torii gate|埃菲尔铁塔 Eiffel Tower|卢浮宫 the Louvre|凯旋门 Arc de Triomphe|圣家堂 Sagrada Familia|斗兽场 Colosseum|比萨斜塔 Leaning Tower of Pisa|大本钟 Big Ben|金字塔 pyramids|狮身人面像 Great Sphinx|自由女神像 Statue of Liberty|泰姬陵 Taj Mahal|吴哥窟 Angkor Wat|牌坊 paifang (a Chinese memorial archway)|凉亭 Chinese pavilion|石狮子 stone guardian lions|城隍庙 City God Temple|茶馆 teahouse|报刊亭 newsstand
外卖小哥 food delivery rider/courier/deliveryman|外卖员 food delivery rider/courier/deliveryman|快递员 courier|快递小哥 courier|环卫工人 sanitation worker/street cleaner/street sweeper|交警 traffic police officer|城管 city management officer|保安 security guard|消防员 firefighter/fireman/firemen|宇航员 astronaut/spaceman/cosmonaut|航天员 astronaut/spaceman/cosmonaut|木匠 carpenter/woodworker|铁匠 blacksmith|石匠 stonemason|裁缝 tailor|绣娘 embroiderer|厨师 chef/cook|糕点师 pastry chef|面点师 dough chef|茶艺师 tea ceremony master|咖啡师 barista|理发师 barber|修鞋匠 cobbler|皮匠 leatherworker|货郎 street peddler|郎中 traditional Chinese doctor|老中医 traditional Chinese doctor|渔夫 fisherman|渔民 fisherman|猎人 hunter/huntsman|牧民 herder|道士 Taoist priest|和尚 Buddhist monk|尼姑 Buddhist nun|侠客 wandering swordsman|剑客 swordsman|书生 young scholar in a long robe|书童 young page boy|丫鬟 maidservant|太监 palace eunuch|皇帝 Chinese emperor|皇后 Chinese empress|贵妃 imperial consort|将军 general (in armor)|锦衣卫 Ming imperial guard|衙役 yamen runner|京剧演员 Peking opera performer|花旦 huadan (a Peking opera young female role)|武生 wusheng (a Peking opera warrior role)|说书人 storyteller|驯兽师 animal trainer|考古学家 archaeologist|法医 forensic doctor/coroner|潜水员 diver|飞行员 pilot/aviator|空姐 flight attendant|机长 airline captain|瓦匠 bricklayer|电焊工 welder|陶艺师 potter|调酒师 bartender
舞狮 lion dance|舞龙 dragon dance|皮影戏 shadow puppetry|皮影 shadow puppets|剪纸 paper-cutting|春联 red Spring Festival couplets|对联 red couplets|红灯笼 red lanterns|灯笼 lanterns|孔明灯 sky lanterns|河灯 floating river lanterns|鞭炮 firecrackers|红包 red envelopes|中国结 Chinese knot|京剧 Peking opera|川剧变脸 Sichuan opera face-changing|变脸 face-changing (a Sichuan opera act)|脸谱 painted opera mask|太极拳 tai chi/taiji|太极 tai chi/taiji|广场舞 square dancing|踢毽子 kicking a shuttlecock|毽子 jianzi (a feathered shuttlecock)|空竹 diabolo|陀螺 spinning top|麻将 mahjong|围棋 Go (the board game)|国际象棋 chess|象棋 Chinese chess|羽毛笔 quill pen|毛笔 calligraphy brush|宣纸 rice paper|砚台 inkstone|文房四宝 calligraphy tools|青花瓷 blue and white porcelain|紫砂壶 Yixing clay teapot|盖碗 lidded tea bowl|算盘 abacus|铜镜 bronze mirror|香炉 incense burner|糖人 blown sugar figure|风筝 kite|风铃 wind chime|竹蜻蜓 bamboo dragonfly toy|兔儿爷 Lord Rabbit clay figure|泥人 clay figurine|不倒翁 roly-poly toy|拨浪鼓 rattle drum|暖水瓶 thermos flask|搪瓷杯 enamel mug|蒲扇 palm-leaf fan|煤炉 coal stove|炕 kang (a heated brick bed)
梅花 plum blossoms|腊梅 wintersweet blossoms|桃花 peach blossoms|樱花 cherry blossoms/sakura|梨花 pear blossoms|杏花 apricot blossoms|海棠 crabapple blossoms|牡丹 peonies|芍药 herbaceous peonies|荷花 lotus flowers|睡莲 water lilies|桂花 osmanthus blossoms|菊花 chrysanthemums|玉兰花 magnolia flowers|白玉兰 white magnolia|西兰花 broccoli|君子兰 clivia|铃兰 lily of the valley|郁金香 tulips|兰花 orchids|水仙 daffodils|杜鹃花 azaleas|茶花 camellias|山茶 camellias|绣球花 hydrangeas|紫藤 wisteria|蒲公英 dandelions|向日葵 sunflowers|满天星 baby's breath|彼岸花 red spider lilies|薰衣草 lavender|油菜花 rapeseed flowers|芦苇 reeds|狗尾巴草 green foxtail grass|银杏 ginkgo|枫叶 maple leaves|梧桐 plane trees|垂柳 weeping willows|柳树 willow trees|胡杨 desert poplars|竹林 bamboo grove/bamboo forest|含羞草 mimosa|多肉 succulent plants|仙人掌 cactus|爬山虎 Boston ivy|绿萝 pothos plant|青苔 moss|灵芝 lingzhi mushroom
瓜子脸 oval face|鹅蛋脸 oval face|丹凤眼 phoenix eyes (long, upturned)|桃花眼 almond-shaped eyes with upturned corners|柳叶眉 thin arched eyebrows|麻花辫 braided pigtails/braid/plait|双马尾 twin tails|丸子头 hair bun|齐刘海 blunt bangs|寸头 crew cut/buzz cut|公主切 hime cut
"""
# Words that hold the characters of a name and mean something else, or run into one from the word before.
OTHERS = """
罗马车 宝马车 悍马车 斑马车 赛马车 人马车 黄山羊肠 黄山羊肉 黄山羊毛毯 黄山羊毛衣 黄山羊毛衫 黄山羊毛线 黄山羊毛毡 黄山羊绒 黄山羊奶 黄山羊皮 黄山坡 黄山丘 黄山谷 金黄山 土黄山 焦黄山 中华山 九华山 光华山 年华山 阿尔泰山 稳如泰山 重于泰山 泰山压顶 成长城 生长城 增长城 市长城 长城市 东西湖 山西湖 陕西湖 江西湖 广西湖 西湖泊
武汉服 好汉服 校服务 学校服 高校服 高铁塔 高铁架 高铁门 高铁丝 高铁栏 高铁轨 满地铁 土地铁 地铁皮 地铁链 合法斗 无法斗 方法斗 魔法斗 法斗篷 法斗争 法斗气 反对联 面对联 相对联 对联手 飞机长 手机长 相机长 机长长 改变脸 变脸色 转变脸 无法医 没法医 方法医
金毛毯 金毛衣 金毛线 金毛茸 金毛绒 金毛巾 黄金毛 图书生 秘书生 读书生 看书生 龙眼睛 恐龙眼 巨龙眼 飞龙眼 金龙眼 白龙眼 黑龙眼 龙眼中 龙眼里 龙眼神 海象征 上海象 古城管 城管道 花生长 花生机 花生出 花生动 花生活 花生命 北京巴 知道士 街道士 赛道士 跑道士 道士兵
修道士 传道士 卫道士 皇太极 太极其 太极端 黄金鱼 一步摇 脚步摇 步摇晃 步摇摆 步摇头 步摇动 太空姐 天空姐 第二胡 大鼓励 大鼓舞 大鼓掌 海马路 上海马 海马体 厨房车 住房车 周围棋 范围棋 厘米线 毫米线 千米线 平米线 玉米线 纳米线 米线条 米线索 守宫殿 守宫门 守宫女 看守宫 镇守宫
确保安 保安全 环保安 和服务 和服装 和服饰 和尚未 沙和尚 长号码 长号角 长号令 核桃花 樱桃花 桃花源 桃花心木 面如桃花 桃花运 荷兰花 水泥人 泥人行 水仙女 水仙子 山水乡 水乡村 黄金雕 金雕像 金雕塑 金雕刻 金雕花 美短片 美短裙 美短发 美短剧 美短袖 美短视频 英短片 英短剧 高山茶 深山茶 黄山茶 山茶园 山茶叶 山茶馆 山茶田
奶奶茶 女郎中 新郎中 牛郎中 河灯光 河灯火 河灯影 河粉色 河粉红 河粉碎 放松狮 轻松狮 上海牛 上海狮 水牛奶 水牛城 青春联 北京剧 京剧烈 飞舞龙 飞舞狮 跳舞龙 跳舞狮 共青团 三青团 青团队 调皮蛋 顽皮蛋 皮影响 英寸头 尺寸头 一寸头 面包子 土包子 灯笼罩 灯笼裤 灯笼椒 红包裹 红包装 红包围 通红包 交叉车
比熊猫 比熊大 相比熊 凉皮肤 凉皮鞋 空竹林 空竹篮 空竹筐 山竹林 山竹海 皮卡通 皮卡片 计算盘 小算盘 边牧场 边牧民 边牧羊 一边牧 旁边牧 河边牧 海边牧 湖边牧 路边牧 山边牧 蒙古牧 远古牧 古牧场 古牧羊 很多肉 许多肉 好多肉 多肉块 多肉片 狼多肉少 傻瓜子 脑瓜子 脑袋瓜子
花卷起 花卷入 花卷曲 花卷发 浪花卷 雪花卷 戴胜利 蝉翼 蝉联 噤若寒蝉 一丘之貉 游牧民 天鹅绒 老油条 梨花带雨 莲蓬头 梅花桩 铜锣湾 陀螺仪 猕猴桃 炒鱿鱼 哈萨克斯坦 孔雀石 将军肚 老鹰乐队 恐龙猫 沙龙猫 龙猫着腰 龙猫巴士 龙猫公交 龙猫电影 龙猫玩偶 龙猫公仔 花生米色 山海棠 蓝猫头 白鹭洲 香炉峰 天坛医院 石海豹 空房车 石油条 喝茶花 眉毛笔 睫毛笔 路灯笼
战斗机器 战斗机械 战斗机甲 战斗机关 无人机器 无人机械 无人机甲 混凝土楼 泥土楼 广场舞台 广场舞美 中国结婚 中国结束 女皇后 外交警 运河灯 棉花卷 花生日 月饼干 燃烧饼 大海象征 大海马上 精美短 优美短 完美短 教皇帝 拉面前 隐藏狐
孔雀蓝 孔雀绿 骆驼色 樱花粉 梨花木 桃花木 山地铁 基地铁 工地铁 草地铁 雪地铁 湿地铁 绿地铁 空地铁 高地铁 营地铁 墓地铁 场地铁 阵地铁
"""

# Traditional characters used in names, each before its simplified one.
TRADITIONAL = dict(zip(*[iter(
    '東东絲丝臨临麗丽烏乌樂乐鄉乡書书雲云亞亚親亲倉仓傘伞體体俠侠儒儒兒儿蘭兰關关興兴獸兽軍军沖冲涼凉鳳凤凱凯擊击劃划劉刘剛刚劍剑劇剧動动醫医華华單单賣卖盧卢衛卫壓压廚厨雙双發发髮发變变葉叶號号後后吳吴員员嗩唢團团園园圍围國国圓圆聖圣場场壇坛墜坠塤埙牆墙壺壶複复復复頭头夾夹奪夺媽妈嬌娇孫孙學学寶宝賓宾寫写將将爾尔嘗尝層层嶽岳峽峡島岛崗岗帥帅師师帶带幹干廣广廟庙廳厅張张彎弯彈弹當当錄录徹彻懶懒戲戏戰战撲扑拋抛擔担揀拣掃扫掛挂捲卷搖摇攝摄攤摊擺摆斷断無无舊旧時时曆历曬晒機机雜杂楊杨楓枫櫻樱樹树橋桥檯台臺台權权歐欧殲歼毀毁氣气漢汉湯汤溝沟淺浅漿浆濟济濤涛灑洒灘滩灣湾燈灯靈灵爐炉煙烟燒烧燙烫熱热煉炼爺爷牽牵獨独獅狮獵猎貓猫獺獭環环瑪玛瓊琼電电畫画療疗監监蓋盖盤盘矚瞩礦矿碼码禿秃種种穩稳窯窑竄窜筆笔籠笼簫箫簷檐糧粮紅红約约納纳紙纸線线絨绒結结綁绑繡绣維维綠绿緬缅綢绸編编縫缝纜缆羅罗聯联腸肠膚肤膠胶腦脑腳脚臉脸臘腊艙舱藝艺蘆芦蒼苍蘇苏蘋苹莖茎蓮莲瑩莹螢萤薩萨蔥葱蕭萧藍蓝薔蔷蠟蜡蠍蝎蟲虫蝦虾蟻蚁螞蚂蠻蛮螄蛳蟬蝉蠑蝾銜衔襖袄襪袜裝装襠裆襴褴見见覺觉警警說说調调譜谱豬猪貍狸貴贵貼贴貨货賽赛趕赶躍跃車车軌轨輪轮轎轿轆辘辮辫邊边達达過过邁迈還还遊游運运鄰邻醬酱釀酿釋释裡里裏里鐘钟鍾钟鐵铁鈴铃銅铜鏟铲銀银鍋锅鋒锋鑼锣錦锦鏡镜長长門门閘闸陽阳陰阴陸陆隊队階阶際际雞鸡雛雏電电靈灵靜静韓韩頂顶項项頤颐頸颈顏颜風风飛飞飯饭飲饮飩饨餃饺餅饼餄饸餡馅館馆餛馄饃馍饅馒馬马馴驯駝驼駱骆騎骑騾骡驢驴驍骁鬢鬓鬧闹鬥斗魚鱼魷鱿鮮鲜鯉鲤鯛鲷鯨鲸鰩鳐鱝鲼鱷鳄鰭鳍鳥鸟鳴鸣鷗鸥鴉鸦鴨鸭鴞鸮鴦鸯鴛鸳鵑鹃鵝鹅鵜鹈鵡鹉鵪鹌鵲鹊鶘鹕鷀鹚宮宫對对尋寻壽寿護护報报條条極极樓楼漸渐漁渔滾滚滿满潛潜點点獼猕蝟猬筍笋箏筝節节藥药遞递鬱郁黃黄撥拨猻狲駿骏寬宽異异懸悬揚扬硯砚餈糍糉粽緹缇葦苇灕漓鵰雕鞦秋韆千絃弦摺折砲炮籐藤犛牦氂牦峯峰優优傳传務务勵励響响圖图塊块確确祕秘籃篮視视計计許许讀读穀谷轉转輕轻遠远鏈链鎮镇陣阵陝陕隱隐飾饰頻频頑顽儀仪範范營营褲裤氈毡樁桩徵征濕湿欄栏寵宠飼饲養养餵喂麪面鬆松䴉鹮勝胜乾干衝冲吶呐壎埙衚胡衕同鸕鸬鶴鹤鸚鹦鷲鹫鷺鹭鹮鹮鷹鹰鶯莺鹽盐麥麦麵面齊齐龍龙龜龟蘿萝蔔卜檸柠馱驮絨绒鬍胡鬚须齡龄糰团粵粤漿浆鴿鸽')] * 2))


def _read():
    rows = (each.split(' ', 1) for line in TABLE.strip().split('\n') for each in line.split('|'))
    return {zh: en for zh, en in rows}


NAMES = _read()
_ANY = re.compile(r'(?<!叫)(?<!叫做)(?<!名为)(?<!取名)(?:%s)' % '|'.join(sorted(map(re.escape, [*NAMES, *OTHERS.split()]), key=len, reverse=True)))
# Words many names share: finding only these does not say it is the same thing.
SHARED = set('panda village bamboo wooden metal clay instrument string stringed stick short haired narrow sticky shaped style mixed breed beijing china opera face skin made held two three seven dog cat bird fish flower blossom tree plant chinese traditional red white black golden gold blue green yellow brown grey silver giant great large small long old big'.split())
# A part of the scene that says what is not to be seen, or not any more.
WITHOUT = re.compile('[^，。；！？,.;!?\\n]*(?:不要|不能|不出现|不再|没有|避免|去掉|去除|删掉|换成|变成|改成|禁止)[^，。；！？,.;!?\\n]*')
# 龙猫 is a pet and the Chinese name of Totoro. What the whole scene says of it tells which; when it says neither, the model
# is told both.
FILM = re.compile('宫崎骏|吉卜力|《龙猫》|猫巴士|龙猫巴士|[Tt]otoro|(?:动画|动画片|动漫|电影|影片|片子)(?:里面|里边|里|中)?的?龙猫')
PET = re.compile('宠物|笼|木屑|毛丝鼠|仓鼠|跑轮|滚轮|浴沙|饲养|喂食|提摩西草')
KANA = re.compile('[\u3041-\u3096\u30a1-\u30fa]')
ONE = dict(cacti='cactus', geese='goose', mice='mouse', children='child', men='man', women='woman', feet='foot', teeth='tooth', leaves='leaf', wolves='wolf', loaves='loaf', scarves='scarf', knives='knife')
PLAIN = set('a an the of in on and with china its his her chinese dog cat boat giant train trees tree flowers flower blossoms traditional small large old big little'.split())
COUNTS = dict(zip('两二三四五六七八九十', ('two|2|both|pair|couple|another|twin', 'two|2|both|pair|couple|another|twin', 'three|3|trio', 'four|4', 'five|5', 'six|6', 'seven|7', 'eight|8', 'nine|9', 'ten|10')))
COUNTED = re.compile('(?<![第十百一二三四五六七八九])([两二三四五六七八九十])(只|位|名|条|头|匹|辆|架|艘|个(?=人|男|女|小(?!时)|老|孩|朋友|宇航|机器人))(?!小?(?:手|脚|腿|眼|耳|胳膊|翅|爪|角|鞋|尾|辫|麻花辫|长腿|大))')
COLOURS = {'红': 'red|crimson|scarlet|ruby|maroon|burgundy|vermilion', '蓝': 'blue|navy|azure|cobalt|indigo|sapphire', '绿': 'green|emerald|jade|olive', '黄': 'yellow|gold|golden|amber',
           '橙': 'orange', '橘': 'orange', '紫': 'purple|violet|lavender|lilac', '粉': 'pink|rose', '粉红': 'pink|rose', '黑': 'black|ebony|jet', '白': 'white|ivory|snowy|cream|beige',
           '灰': 'gray|grey|silver', '棕': 'brown|tan|chestnut|bronze', '褐': 'brown|tan|chestnut', '金': 'gold|golden|blond|blonde', '银': 'silver|silvery'}
COLOURED = re.compile('(粉红|[红蓝绿黄橙橘紫粉黑白灰棕褐金银])色')


def simple(text):
    return ''.join(TRADITIONAL.get(each, each) for each in text)


def named(scene):
    """The names of the table in `scene`, each with its English; a name inside a longer one is not one of its own."""
    if KANA.search(scene):
        return {}           # Japanese writes other things with the same characters
    scene = simple(scene)
    rows = {found: NAMES[found] for found in _ANY.findall(scene) if found in NAMES}
    if '龙猫' in rows and (FILM.search(scene) or PET.search(scene)):
        rows['龙猫'] = 'Totoro' if FILM.search(scene) else NAMES['龙猫'].split('/')[0]
    return rows


def shown(scene):
    """What a rewrite is told of them, or ''."""
    rows = named(scene)
    if '/Totoro' in rows.get('龙猫', ''):
        rows['龙猫'] = 'Totoro when the scene means the film character, chinchilla when it means the small grey pet'
    return '\n\nNames in the scene and the English to use for each:\n' + '\n'.join('- %s = %s' % (zh, en.split('/')[0]) for zh, en in rows.items()) if rows else ''


def _words(text):
    """The words of an English text, small and without accents."""
    flat = ''.join(c for c in unicodedata.normalize('NFKD', text.replace('\u2019', "'").lower()) if not unicodedata.combining(c))
    return re.findall("[a-z']+", flat)


def _forms(word):
    """A word as it may stand for one or for several."""
    word = word.replace("'", '')
    ways = {word, ONE.get(word, word)}
    for end, single in (('ies', 'y'), ('es', ''), ('s', '')):
        if word.endswith(end) and len(word) > len(end) + 2:
            ways.add(word[:-len(end)] + single)
    return ways


def written(name, text):
    """How much of `name`, or of another word for it, is in `text`: 2 all of it, 1 a part that tells it from other things, 0
    none."""
    words = _words(text)
    there, joined, most = set().union(*map(_forms, words)), ''.join(words), 0
    for way in re.sub(r'\(.*?\)', '', name).split('/'):
        told = [w for w in _words(way) if w not in PLAIN and len(w) > 1] or _words(way)
        found = [w for w in told if _forms(w) & there or len(w) > 4 and w in joined]
        own = any(not _forms(w) & SHARED for w in found)        # else only the whole name says it: a village is no village dog
        most = max(most, 2 if len(found) == len(told) and (own or ' '.join(_words(way)) in ' '.join(words)) else 1 if own else 0)
    explained = [w for part in re.findall(r'\((.*?)\)', name) for w in _words(part) if w not in PLAIN and len(w) > 3]
    if not most and any(_forms(w) & there and not _forms(w) & SHARED for w in explained):
        most = 1        # said in other words: candied hawthorn for tanghulu
    return most


def _another(zh, text, asked=()):
    """Whether `text` writes another name of the table in the place of `zh`: a giant panda for a red panda. `asked`: the
    other names of the scene, which belong there."""
    flat, name = ' '.join(_words(text)), re.sub(r'\(.*?\)', '', NAMES[zh])
    if ' '.join(_words(name.split('/')[0])) in flat:
        return False
    own = set().union(*(_forms(w) for w in _words(name)))
    own = own - SHARED or own
    for en in {NAMES[each] for each in NAMES if each != zh and each not in asked} - {NAMES[zh]}:
        for way in re.sub(r'\(.*?\)', '', en).split('/'):
            words = [w for w in _words(way) if w not in PLAIN]
            if any(_forms(w) & own for w in words) and not all(_forms(w) & own for w in words) and ' '.join(words) in flat:
                return True
    return False


# "a small grey chinchilla": only words that say what it is like stand between, so nothing else of the sentence is taken with it.
_LIKE = (r'(?:(?:very|small|little|tiny|large|big|giant|round|plump|chubby|fat|fluffy|furry|soft|cute|adorable|gentle|sleepy|sleeping|gr[ae]y|greyish|grayish|white|'
         r'black|brown|blue|silver|light|dark|pale|young|old|baby|wild|pet|single|lone|real|cartoon|animated)(?:,\s*|\s+|-)(?:and\s+)?)*')
_CALLED = re.compile(r'(?i)\b((?:an?|the)\s+%schinchilla),?\s+(?:named|called|known as)\s+["\u201c]?totoro\b["\u201d]?' % _LIKE)
# The same animal told twice in one place, "Totoro, a giant grey chinchilla," and "the chinchilla, Totoro,": the half that goes, for each.
_ALSO = (re.compile(r'(?i)(?<=\btotoro)(?:,\s+(?:an?|the)\s+%schinchilla\b(?:,|(?=[.;:!?\n]|$))|\s+the\s+%schinchilla\b(?!-)|\s*\((?:an?|the)?\s*%schinchilla\))' % ((_LIKE,) * 3)),
         re.compile(r'(?i)(?<=\bchinchilla)(?:,\s+(?:resembling\s+|like\s+)?(?:the\s+)?totoro\b(?:,|(?=[.;:!?\n]|$))|\s+totoro\b(?!-)|\s*\(totoro\))'))
# Another animal in a sentence of its own that has nothing else in it; the first sentence of a shot is no such one, so no shot is left empty.
_BESIDE = re.compile(r'(?i)(?<=[.!?])[ \t]+(?:an?|another|one|two|three|some|several)\s+(?:other\s+)?%schinchillas?\b'
                     r'(?:(?!\b(?:totoro|an?|the|his|her|its|their|while|as|and|with|who|whom|to|at|by|says?|asks?)\b)[^.!?\n<"\u201c])*[.!?](?=\s|$)' % _LIKE)
_PET_WORDS = re.compile(r'(?i)\b(?:an?|the)\s+%schinchilla\b(?!-)|\bchinchilla\b(?!-)' % _LIKE)


def one_longmao(scene, text):
    """An English rewrite with Totoro and a chinchilla for the one 龙猫 of the scene, told as one of them: the one the scene
    means, else the one the rewrite says more often. Asked to write it again, the model wrote both again. A scene that means
    both, or has one of the words itself, is left as it is written."""
    flat = simple(scene)
    if ('龙猫' not in named(scene) or re.search('(?i)毛丝鼠|totoro|chinchilla', flat) or FILM.search(flat) and PET.search(flat)
            or not (re.search(r'(?i)\btotoro', text) and re.search(r'(?i)\bchinchilla', text))):
        return text
    count = lambda word: len(re.findall(r'(?i)\b' + word, text))
    film = bool(FILM.search(flat)) or not PET.search(flat) and count('totoro') >= count('chinchilla')

    def one(part):
        if not film:
            part = _ALSO[1].sub('', _CALLED.sub(r'\1', part))
            return re.sub(r'(?i)(^|[.!?\]:]\s+)?(?:\b(?:an?|the)\s+)?\btotoro\b(?!-)',
                          lambda m: m.group(1) + 'The chinchilla' if m.group(1) is not None else 'the chinchilla', part)
        part = _ALSO[0].sub('', _CALLED.sub('Totoro', part))
        if re.search(r'(?i)\btotoro', _BESIDE.sub('', part)):
            part = _BESIDE.sub('', part)
        return _PET_WORDS.sub('Totoro', part)
    pieces = re.split(r'(<d>.*?</d>|"[^"\n]*"|\u201c[^\u201d\n]*\u201d)', text, flags=re.S)       # spoken or written words are the user's
    if all(re.search(r'(?i)\b' + word, ' '.join(pieces[::2])) for word in ('totoro', 'chinchilla')):
        pieces[::2] = [one(part) for part in pieces[::2]]
    return ''.join(pieces)


def lost(scene, text):
    """What an English rewrite `text` of `scene` changed or left out: names of the table (`subject` when
    no word of it is there, or it is another thing), how many, and colours. What the scene does not want is not looked for. Nothing
    for a rewrite that is not in English."""
    if len(re.findall('[\u3400-\u9fff]', text)) * 5 > len(re.findall('[A-Za-z]', text)):
        return []
    scene = WITHOUT.sub(' ', simple(scene))
    low, plain = text.lower(), scene
    has = lambda words: re.search(r'(?<![a-z\d])(?:%s)(?![a-z\d])' % words, low)
    asked = named(scene)
    def part(zh, en):
        there = written(en, text)
        # Written in full by a word of its own, it is there, whatever else is said of it: a weeping willow is a willow.
        whole = there == 2 and any(w not in PLAIN and not _forms(w) & SHARED for w in _words(re.sub(r'\(.*?\)', '', en)))
        return there if whole or not _another(zh, text, asked) else 0
    names = [(zh, en, part(zh, en)) for zh, en in asked.items() if zh not in simple(text)]
    return ([dict(kind='name' if part else 'subject', word=zh, english=en.split('/')[0]) for zh, en, part in names if part < 2] +
            [dict(kind='count', word=''.join(found), english=COUNTS[found[0]].split('|')[0]) for found in dict.fromkeys(COUNTED.findall(plain)) if not has(COUNTS[found[0]])] +
            [dict(kind='colour', word=found + '色', english=COLOURS[found].split('|')[0]) for found in dict.fromkeys(COLOURED.findall(plain)) if not has(COLOURS[found])])
