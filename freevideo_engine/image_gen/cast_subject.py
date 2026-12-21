"""What a character card's description is about: a person, or a real animal (a four-legged animal, a bird, a fish).

One judgement for the page and the engine (cast_views.page_views hands it to the page with the views). The default is a
person: a description is an animal only when its subject, the head word of its first phrase, is an animal ("a red fox with
a bushy tail", "一只橘色的猫", "Un zorro rojo con la cola esponjosa"), and nothing in it is a person's word, clothes, a
name given ("called", 叫...) or the words of a man who is also a beast (werewolf, 狼人). An animal word anywhere else
("a woman holding her cat", "扎马尾的姑娘", "fox eyes", "crow's feet") is not the subject. A mistake costs the picture the
card had before this judgement; the other way, a person drawn as an animal, would spoil the card, so a doubt is a person.

The words are the languages of the app's menus (English, Chinese simplified and traditional, German, Spanish, French,
Indonesian, Portuguese, Russian, Ukrainian, Turkish). A local prompt model may be asked (`ask`) only when the lists find
neither an animal subject nor a person word; no model is connected yet.
"""
import re

PERSON, ANIMAL, BIRD, FISH = 'person', 'animal', 'bird', 'fish'
SUBJECTS = (PERSON, ANIMAL, BIRD, FISH)
# Said in the picture's words when a person is drawn from a description that names no clothes: it keeps the clothes the description
# gives, and otherwise asks for the outfit of the profession or role (an astronaut, a bride), everyday clothes when there is none.
WEAR_SENTENCE = 'The person wears the clothes given in this description; if none are given, the complete outfit of their profession or role, or everyday clothes. '

# Endings a word may take in each script (case, number): a word is whole, with one of these or none.
_ENDS = {
    'en': r'(?:s|es)?', 'de': r'(?:e|en|er|es|s|n)?', 'es': r'(?:s|es)?', 'pt': r'(?:s|es)?', 'fr': r'(?:s|x)?', 'id': r'',
    # Nominative and accusative only: a genitive plural ("укротитель тигров") is a modifier, not the subject.
    'ru': r'(?:а|у|ы|и|я|ю)?',
    'uk': r'(?:а|у|и|і|я|ю)?',
    'tr': r'(?:lar|ler|ları|leri)?(?:nın|nin|nun|nün|ın|in|un|ün|dan|den|tan|ten|da|de|ta|te|ya|ye|yı|yi|a|e|ı|i|u|ü)?',
}

# language -> kind -> words, separated by '|'. Latin and Cyrillic words are matched whole; Chinese ones anywhere.
_WORDS = {
    'en': dict(
        animal='capybara|capybaras|hyena|hyenas|fox|foxes|cat|kitten|dog|puppy|puppies|wolf|wolves|bear|rabbit|bunny|bunnies|deer|horse|pony|ponies|cow|pig|sheep|lamb|goat|'
               'tiger|lion|leopard|cheetah|elephant|monkey|panda|squirrel|raccoon|hedgehog|mouse|mice|rat|hamster|otter|badger|donkey|camel|'
               'giraffe|zebra|kangaroo|koala|frog|turtle|tortoise|lizard|snake|crocodile|alligator|dinosaur|dragon|shiba|shiba inu|corgi|'
               'labrador|retriever|husky|huskies|poodle|bulldog|dachshund|beagle|siamese|tabby|hyena|capybara|lynx|bobcat|cougar|puma|jaguar|panther|'
               'wolverine|meerkat|lemur|sloth|armadillo|anteater|platypus|beaver|moose|elk|bison|buffalo|ox|alpaca|llama|reindeer|antelope|gazelle|'
               'rhino|hippo|gorilla|chimpanzee|orangutan|baboon|ferret|weasel|mink|skunk|possum|bat|seal|walrus|polar bear|boar|piglet|calf|foal|cub|'
               'gecko|chameleon|iguana|toad|python|viper|pangolin|snow leopard|red panda|fennec',
        bird='parrot|macaw|cockatoo|budgie|parakeet|owl|eagle|hawk|falcon|crow|raven|sparrow|swan|duck|goose|geese|chicken|rooster|penguin|'
             'flamingo|pigeon|dove|peacock|hummingbird|robin|canary|toucan|bird',
        fish='fish|fishes|goldfish|koi|carp|shark|salmon|trout|clownfish|seahorse|dolphin|whale|ray',
        person='woman|women|man|men|girl|boy|lady|gentleman|person|people|human|child|children|kid|lad|guy|grandmother|grandfather|grandma|'
               'grandpa|mother|father|mr|mrs|ms|dr|captain|chef|cook|doctor|nurse|teacher|king|queen|prince|princess|knight|wizard|witch|'
               'pirate|detective|soldier|scientist|student|police|officer|farmer|worker|cowboy|burglar|thief|spy|named|called|werewolf|'
               'wolfman|anthropomorphic|humanoid|cosplay|mascot|furry|fursuit|lady|gal|dude|bride|groom|lord|emperor|general|samurai|swordsman|ninja|warrior|hero|heroine|toddler|tamer|trainer|rider|owner|handler|keeper|hunter|fisherman|shepherd|rancher|mom|dad|mum|aunt|uncle|sister|brother|daughter|son|wife|husband|teenager|ballerina|dancer|singer|actor|actress|model|blonde|brunette|someone|somebody|boyfriend|girlfriend|youth|elder|old man|old woman|stranger|wanderer|traveler|traveller|villager|merchant|monk|nun|priest|sailor|pilot|astronaut|firefighter|athlete|artist|painter|musician|writer|author|barista|waiter|waitress|bartender|mechanic|engineer|lawyer|judge|guard|bodyguard|assassin|thief|vampire|zombie|elf|dwarf|orc|goblin|fairy|angel|demon|princeling',
        garment='dressed|clad|coat|raincoat|jacket|blazer|trench|parka|hoodie|sweater|jumper|cardigan|shirt|t-shirt|tee|'
                'blouse|vest|dress|skirt|gown|suit|uniform|scrubs|overalls|trousers|pants|jeans|shorts|leggings|robe|cloak|apron|tunic|kimono|'
                'armor|armour|costume'),
    'de': dict(
        animal='fuchs|füchse|katze|kätzchen|hund|welpe|wolf|bär|hase|kaninchen|hirsch|reh|pferd|pony|kuh|schwein|schaf|lamm|ziege|tiger|löwe|'
               'leopard|gepard|elefant|affe|panda|eichhörnchen|waschbär|igel|maus|ratte|hamster|otter|dachs|esel|kamel|giraffe|zebra|känguru|'
               'koala|frosch|schildkröte|eidechse|schlange|krokodil|dinosaurier|drache|dackel|schäferhund',
        bird='papagei|eule|adler|falke|rabe|krähe|spatz|schwan|ente|gans|huhn|hahn|pinguin|flamingo|taube|pfau|kolibri|vogel|kanarienvogel|tukan',
        fish='fisch|goldfisch|karpfen|hai|lachs|forelle|clownfisch|seepferdchen|delfin|wal|rochen',
        person='frau|mann|mädchen|junge|person|mensch|leute|dame|herr|kind|oma|opa|großmutter|großvater|mutter|vater|kapitän|koch|köchin|'
               'arzt|ärztin|lehrer|lehrerin|könig|königin|prinz|prinzessin|ritter|zauberer|hexe|pirat|detektiv|soldat|wissenschaftler|'
               'student|polizist|bauer|arbeiter|namens|genannt|werwolf|vermenschlicht|menschlich|braut|bräutigam|schüler|studentin|besitzer|jäger|reiter|oma|opa|tante|onkel|schwester|bruder|tochter|sohn|ehefrau|ehemann|teenager|tänzerin|sängerin|schauspieler|mönch|nonne|priester|seemann|pilot|astronaut|krieger|held|heldin|kaiser|kämpfer|fremder|händler',
        garment='trägt|tragen|getragen|gekleidet|anzug|mantel|jacke|hemd|kleid|rock|hose|uniform|umhang|'
                'rüstung|schürze'),
    'es': dict(
        animal='zorro|gato|gatito|perro|cachorro|lobo|oso|conejo|ciervo|caballo|poni|vaca|cerdo|oveja|cordero|cabra|tigre|león|leopardo|guepardo|'
               'elefante|mono|panda|ardilla|mapache|erizo|ratón|rata|hámster|nutria|tejón|burro|camello|jirafa|cebra|canguro|koala|rana|'
               'tortuga|lagarto|serpiente|cocodrilo|dinosaurio|dragón|zorra|gata|perra|loba|osa',
        bird='loro|papagayo|guacamayo|búho|águila|halcón|cuervo|gorrión|cisne|pato|ganso|gallina|gallo|pingüino|flamenco|paloma|pavo real|'
             'colibrí|pájaro|ave|canario|tucán',
        fish='pez|peces|carpa|tiburón|salmón|trucha|caballito de mar|delfín|ballena|raya',
        person='mujer|hombre|niña|niño|chica|chico|persona|gente|señor|señora|anciano|anciana|joven|capitán|cocinero|cocinera|chef|médico|médica|'
               'doctor|doctora|maestro|maestra|profesor|profesora|rey|reina|príncipe|princesa|caballero|mago|bruja|pirata|detective|soldado|'
               'científico|científica|estudiante|policía|granjero|obrero|llamado|llamada|hombre lobo|licántropo|antropomórfico|humanoide|novia|novio|dueño|dueña|jinete|cazador|vaquero|abuela|abuelo|tía|tío|hermana|hermano|hija|hijo|esposa|esposo|adolescente|bailarina|cantante|actor|actriz|monje|monja|sacerdote|marinero|piloto|astronauta|guerrero|héroe|heroína|emperador|extraño|comerciante|muchacha|muchacho|señorita',
        garment='viste|vestido|vestida|lleva|llevando|traje|abrigo|chaqueta|camisa|falda|pantalones|uniforme|'
                'capa|armadura|delantal'),
    'pt': dict(
        animal='raposa|gato|gatinho|cachorro|cão|filhote|lobo|urso|coelho|veado|cavalo|pônei|vaca|porco|ovelha|cordeiro|cabra|tigre|leão|leopardo|'
               'guepardo|elefante|macaco|panda|esquilo|guaxinim|ouriço|rato|hamster|lontra|texugo|burro|camelo|girafa|zebra|canguru|coala|sapo|'
               'tartaruga|lagarto|cobra|serpente|crocodilo|dinossauro|dragão|gata|cadela|loba|ursa',
        bird='papagaio|arara|coruja|águia|falcão|corvo|pardal|cisne|pato|ganso|galinha|galo|pinguim|flamingo|pombo|pavão|beija-flor|pássaro|ave|'
             'canário|tucano',
        fish='peixe|carpa|tubarão|salmão|truta|cavalo-marinho|golfinho|baleia|arraia',
        person='mulher|homem|menina|menino|garota|garoto|pessoa|gente|senhor|senhora|idoso|idosa|jovem|capitão|cozinheiro|cozinheira|chef|médico|'
               'médica|doutor|doutora|professor|professora|rei|rainha|príncipe|princesa|cavaleiro|mago|bruxa|pirata|detetive|soldado|cientista|'
               'estudante|policial|fazendeiro|operário|chamado|chamada|lobisomem|antropomórfico|humanoide|noiva|noivo|dono|dona|caçador|vaqueiro|avó|avô|vovó|vovô|tia|tio|irmã|irmão|filha|filho|esposa|esposo|adolescente|bailarina|cantor|cantora|ator|atriz|monge|freira|padre|marinheiro|piloto|astronauta|guerreiro|herói|heroína|imperador|estranho|comerciante|moça|moço',
        garment='veste|vestido|vestida|usando|usa|terno|casaco|jaqueta|camisa|saia|calça|uniforme|capa|'
                'armadura|avental'),
    'fr': dict(
        animal='renard|chat|chaton|chien|chiot|loup|ours|lapin|cerf|cheval|poney|vache|cochon|mouton|agneau|chèvre|tigre|lion|léopard|guépard|'
               'éléphant|singe|panda|écureuil|raton laveur|hérisson|souris|rat|hamster|loutre|blaireau|âne|chameau|girafe|zèbre|kangourou|koala|'
               'grenouille|tortue|lézard|serpent|crocodile|dinosaure|dragon|renarde|chatte|chienne|louve',
        bird='perroquet|hibou|chouette|aigle|faucon|corbeau|moineau|cygne|canard|oie|poule|coq|manchot|pingouin|flamant|pigeon|colombe|paon|colibri|'
             'oiseau|canari|toucan',
        fish='poisson|poisson rouge|carpe|requin|saumon|truite|hippocampe|dauphin|baleine|raie',
        person='femme|homme|fille|garçon|personne|gens|dame|monsieur|madame|enfant|vieil|vieille|capitaine|cuisinier|cuisinière|chef|médecin|docteur|'
               'professeur|institutrice|roi|reine|prince|princesse|chevalier|magicien|sorcière|pirate|détective|soldat|scientifique|étudiant|'
               'étudiante|policier|fermier|ouvrier|nommé|nommée|appelé|appelée|loup-garou|anthropomorphe|humanoïde|mariée|marié|propriétaire|chasseur|cavalier|cow-boy|grand-mère|grand-père|mamie|papy|tante|oncle|sœur|frère|fils|épouse|époux|adolescent|adolescente|danseuse|danseur|chanteuse|chanteur|acteur|actrice|moine|religieuse|prêtre|marin|pilote|astronaute|guerrier|héros|héroïne|empereur|étranger|marchand|demoiselle|jeune',
        garment='porte|portant|vêtu|vêtue|habillé|habillée|costume|manteau|veste|chemise|robe|jupe|pantalon|'
                'uniforme|cape|armure|tablier'),
    'id': dict(
        animal='rubah|kucing|anak kucing|anjing|anak anjing|serigala|beruang|kelinci|rusa|kuda|sapi|babi|domba|kambing|harimau|singa|macan tutul|'
               'cheetah|gajah|monyet|panda|tupai|rakun|landak|tikus|hamster|berang-berang|luwak|keledai|unta|jerapah|zebra|kanguru|koala|katak|'
               'kura-kura|kadal|ular|buaya|dinosaurus|naga',
        bird='burung|beo|kakatua|burung hantu|elang|rajawali|gagak|pipit|angsa|bebek|ayam|penguin|flamingo|merpati|merak|kolibri|kenari|toucan',
        fish='ikan|ikan mas|koi|hiu|salmon|kuda laut|lumba-lumba|paus|pari',
        person='wanita|perempuan|pria|laki-laki|gadis|anak laki-laki|anak perempuan|orang|nenek|kakek|ibu|bapak|kapten|koki|dokter|guru|raja|ratu|'
               'pangeran|putri|ksatria|penyihir|bajak laut|detektif|tentara|ilmuwan|siswa|mahasiswa|polisi|petani|bernama|manusia serigala|'
               'berpakaian|antropomorfik|humanoid|pengantin|pemilik|pemburu|penunggang|bibi|paman|saudara|anak|istri|suami|remaja|penari|penyanyi|aktor|aktris|biarawan|biarawati|pendeta|pelaut|pilot|astronot|prajurit|pahlawan|kaisar|pedagang|nona|tuan|nyonya',
        garment='memakai|mengenakan|berpakaian|jas|mantel|jaket|kemeja|baju|gaun|rok|celana|seragam|jubah|'
                'baju zirah|celemek'),
    'ru': dict(
        animal='лиса|лис|лисица|лисёнок|лисенок|кошка|кот|котик|котёнок|котенок|собака|пёс|пес|щенок|волк|медведь|кролик|заяц|олень|лошадь|пони|корова|'
               'свинья|овца|ягнёнок|ягненок|коза|тигр|лев|леопард|гепард|слон|обезьяна|панда|белка|енот|ёж|еж|мышь|крыса|хомяк|выдра|барсук|осёл|осел|'
               'верблюд|жираф|зебра|кенгуру|коала|лягушка|черепаха|ящерица|змея|крокодил|динозавр|дракон|шиба-ину|корги|хаски',
        bird='попугай|сова|орёл|орел|сокол|ворон|ворона|воробей|лебедь|утка|гусь|курица|петух|пингвин|фламинго|голубь|павлин|колибри|птица|'
             'канарейка|тукан',
        fish='рыба|рыбка|золотая рыбка|карп|кои|акула|лосось|форель|морской конёк|морской конек|дельфин|кит|скат',
        person='женщина|мужчина|девушка|девочка|мальчик|парень|человек|люди|старик|старуха|бабушка|дедушка|леди|господин|ребёнок|ребенок|капитан|повар|'
               'шеф|врач|доктор|учитель|учительница|король|королева|принц|принцесса|рыцарь|волшебник|ведьма|пират|детектив|солдат|учёный|ученый|'
               'студент|полицейский|фермер|рабочий|мама|папа|по имени|оборотень|антропоморфный|гуманоид|невеста|жених|хозяин|хозяйка|охотник|всадник|ковбой|девчонка|парнишка|мужик|бабка|тётя|тетя|дядя|сестра|брат|дочь|сын|жена|муж|подросток|танцовщица|певица|актёр|актер|актриса|монах|монахиня|священник|моряк|пилот|космонавт|воин|герой|героиня|император|незнакомец|торговец|барышня|молодой|молодая',
        garment='одет|одета|одетый|одетая|носит|надет|костюм|пальто|куртка|рубашка|платье|юбка|брюки|штаны|туфли|ботинки|сапоги|'
                'форма|плащ|доспехи|фартук'),
    'uk': dict(
        animal="лисиця|лис|лисеня|кішка|кіт|котик|кошеня|собака|пес|цуценя|вовк|ведмідь|кролик|заєць|олень|кінь|поні|корова|свиня|вівця|ягня|коза|"
               "тигр|лев|леопард|гепард|слон|мавпа|панда|білка|єнот|їжак|миша|щур|хом'як|видра|борсук|віслюк|верблюд|жираф|зебра|кенгуру|коала|жаба|"
               "черепаха|ящірка|змія|крокодил|динозавр|дракон|корги|хаскі",
        bird='папуга|сова|орел|сокіл|ворон|ворона|горобець|лебідь|качка|гусак|гуска|курка|півень|пінгвін|фламінго|голуб|павич|колібрі|птах|птиця|'
             'канарейка|тукан',
        fish='риба|рибка|золота рибка|короп|акула|лосось|форель|морський коник|дельфін|кит|скат',
        person="жінка|чоловік|дівчина|дівчинка|хлопчик|хлопець|людина|люди|старий|стара|бабуся|дідусь|пані|пан|дитина|капітан|кухар|лікар|доктор|"
               "вчитель|вчителька|король|королева|принц|принцеса|лицар|чарівник|відьма|пірат|детектив|солдат|вчений|студент|поліцейський|фермер|"
               "робітник|мама|тато|на ім|наречена|наречений|господар|господиня|мисливець|вершник|ковбой|тітка|дядько|сестра|брат|донька|син|дружина|чоловік|підліток|танцівниця|співачка|актор|акторка|монах|монахиня|священник|моряк|пілот|космонавт|воїн|герой|героїня|імператор|незнайомець|торговець|панянка|молодий|молода'я|перевертень|вовкулака|антропоморфний|гуманоїд",
        garment='одягнений|одягнена|носить|костюм|пальто|куртка|сорочка|сукня|спідниця|штани|туфлі|черевики|чоботи|'
                'форма|плащ|обладунки|фартух'),
    'tr': dict(
        animal='tilki|kedi|yavru kedi|köpek|yavru köpek|kurt|ayı|tavşan|geyik|midilli|inek|domuz|koyun|kuzu|keçi|kaplan|aslan|leopar|çita|fil|maymun|'
               'panda|sincap|rakun|kirpi|fare|sıçan|hamster|su samuru|porsuk|eşek|deve|zürafa|zebra|kanguru|koala|kurbağa|kaplumbağa|kertenkele|'
               'yılan|timsah|dinozor|ejderha',
        bird='papağan|baykuş|kartal|şahin|karga|serçe|kuğu|ördek|kaz|tavuk|horoz|penguen|flamingo|güvercin|tavus kuşu|sinekkuşu|kuş|kanarya|tukan',
        fish='balık|japon balığı|sazan|köpekbalığı|somon|alabalık|denizatı|yunus|balina|vatoz',
        person='kadın|adam|kız|erkek|çocuk|insan|kişi|bayan|bey|hanım|yaşlı|kaptan|aşçı|doktor|öğretmen|kral|kraliçe|prens|prenses|şövalye|büyücü|'
               'cadı|korsan|dedektif|asker|bilim insanı|öğrenci|polis|çiftçi|işçi|adlı|kurt adam|antropomorfik|insansı|gelin|damat|sahip|avcı|binici|kovboy|teyze|amca|hala|dayı|kız kardeş|erkek kardeş|kızı|oğlu|eş|karısı|kocası|genç|dansçı|şarkıcı|aktör|aktris|rahip|rahibe|denizci|pilot|astronot|savaşçı|kahraman|imparator|yabancı|tüccar|delikanlı',
        garment='giyen|giymiş|giyinmiş|takım elbise|elbise|palto|ceket|gömlek|etek|pantolon|üniforma|pelerin|zırh|'
                'önlük'),
    'zh': dict(
        animal='水豚|穿山甲|鬣狗|小兔|小兔子|东北虎|東北虎|雪豹|山羊|小鹿|小猪|小豬|小羊|老鼠|乌龟|烏龜|青蛙|大象|兔子|狮子|獅子|豹子|猴子|驴子|驢子|猫咪|貓咪|狗狗|小狗|小猫|小貓|老虎|老鼠|海豹|大象|犀牛|河马|河馬|狐狸|狐|猫|貓|狗|柴犬|柯基|哈士奇|金毛|狼|熊|兔|鹿|马|馬|牛|猪|豬|羊|虎|狮|獅|豹|象|猴|熊猫|熊貓|松鼠|浣熊|刺猬|刺蝟|鼠|水獭|水獺|驴|驢|骆驼|駱駝|'
               '长颈鹿|長頸鹿|斑马|斑馬|袋鼠|考拉|无尾熊|無尾熊|蛙|龟|龜|蜥蜴|蛇|鳄|鱷|恐龙|恐龍|龙|龍',
        bird='老鹰|老鷹|小鸟|小鳥|鸭子|鴨子|鸽子|鴿子|燕子|鸟儿|鳥兒|鸟|鳥|鹦鹉|鸚鵡|猫头鹰|貓頭鷹|鹰|鷹|乌鸦|烏鴉|麻雀|天鹅|天鵝|鸭|鴨|鹅|鵝|鸡|雞|企鹅|企鵝|火烈鸟|火鶴|鸽|鴿|孔雀|蜂鸟|蜂鳥|金丝雀|金絲雀|巨嘴鸟|巨嘴鳥',
        fish='鲨鱼|鯊魚|鲸鱼|鯨魚|鲨鱼|鯊魚|鱼|魚|金鱼|金魚|锦鲤|錦鯉|鲨|鯊|三文鱼|三文魚|小丑鱼|小丑魚|海马|海馬|海豚|鲸|鯨',
        person='人|女|男|孩|娃|少年|少女|老头|老太|老爷|老奶|先生|小姐|夫人|公主|王子|国王|國王|皇后|王后|骑士|騎士|战士|戰士|士兵|医生|醫生|护士|護士|老师|老師|'
               '厨师|廚師|船长|船長|侦探|偵探|海盗|海盜|巫师|巫師|魔法师|魔法師|科学家|科學家|学生|學生|警察|农夫|農夫|工人|牛仔|叫|拟人|擬人|兽人|獸人|'
               '主人|妈|媽|爸|爷|奶|姐|妹|哥|弟|姑娘|女生|男生|女子|男子|奶奶|爷爷|大叔|阿姨|叔|姨|同学|小伙|美女|帅哥|剑客|侠|武士|新娘|新郎|老兵|将军|將軍|皇帝|公子|师|師|员|員|郎|妇|婦|翁|婆|僧|尼|道士',
        garment='穿|西装|西裝|外套|大衣|风衣|風衣|雨衣|夹克|夾克|衬衫|襯衫|衫|T恤|毛衣|卫衣|衛衣|马甲|馬甲|旗袍|校服|制服|工装|工裝|裙|裤|褲|牛仔|长袍|長袍|'
                '斗篷|围裙|圍裙|和服|盔甲|服'),
}


def _fragment(language, words):
    """The words of one language as one regular expression's alternatives."""
    words = sorted((word for word in words.split('|') if word), key=len, reverse=True)
    if language == 'zh':
        return '|'.join(re.escape(word) for word in words)
    return r'(?<!\w)(?:%s)%s(?!\w)' % ('|'.join(re.escape(word).replace(r'\ ', r'\s+') for word in words), _ENDS[language])


# The languages whose animal, bird and fish words are used. A language that does not pass the sentence tests is left out
# and its descriptions are drawn as people, as before this judgement; the person words are always read in every language.
ANIMAL_LANGUAGES = ()   # 0.7.6 draws no animals (Parker 12-21): set to ALL_LANGUAGES in 0.7.7
ALL_LANGUAGES = ('en', 'zh', 'de', 'es', 'fr', 'id', 'pt', 'ru', 'tr', 'uk')


# Words that may stand beside an animal in its subject phrase: numbers, colours, sizes, ages, coats and patterns, "cute". A
# phrase with any other word ("lion tamer", "Pawang gajah", "Tiger Woods") is not an animal's: it is drawn as a person. The
# stems of 4 letters or more also take up to 4 more letters (endings); shorter words are exact.
_MODIFIERS = {
    'en': 'a|an|the|one|two|three|some|fluffy|fuzzy|furry|white|black|brown|grey|gray|golden|gold|orange|red|ginger|tabby|spotted|striped|little|small|big|'
          'large|tiny|young|old|baby|cute|adorable|beautiful|pretty|lovely|sleepy|happy|wild|friendly|majestic|elegant|fat|chubby|slim|snowy|silver|blue|'
          'green|yellow|pink|purple|cream|dark|light|colorful|colourful|bright|shiny|calico|giant|real|cartoon|adult|male|female|haired|eyed|tailed|'
          'shiba|inu|retriever|labrador|husky|corgi|persian|siamese|tabby|puppy|kitten|long|short|and|with|bushy|curly|thick|soft|smooth|round|fluffy|sleek|pure|plain|mixed|baby|newborn|grown|tall|huge',
    'de': 'ein|eine|einen|einem|der|die|das|flauschig|weiß|schwarz|braun|grau|golden|orange|rot|getigert|gefleckt|gestreift|klein|groß|jung|alt|süß|schön|niedlich|'
          'wild|shiba|inu|bunt|dick|grün|blau|gelb|rosa|cremefarben|silbern|dunkel|hell|langhaarig|kurzhaarig|echt|und|mit|buschig|weich|rund|zart',
    'es': 'un|una|unos|unas|el|la|blanc|negr|marr|gris|dorad|naranj|roj|atigrad|manchad|rayad|pequeñ|grand|joven|viej|lind|hermos|bonit|tiern|adorabl|'
          'gordit|peludo|esponj|suav|salvaje|bicolor|tricolor|azul|verd|amarill|rosad|crema|plateado|oscur|clar|brillant|colorid|real|y|con|mullid|peludit',
    'pt': 'um|uma|uns|umas|o|a|os|as|branc|pret|marrom|cinz|dourad|laranj|vermelh|rajad|malhad|pequen|grand|jovem|velh|lind|bonit|fofo|fofinh|adoráv|'
          'gordinh|peludo|macio|selvagem|azul|verd|amarel|rosa|creme|prateado|escur|clar|brilhant|colorid|real|e|com|felpud',
    'fr': 'un|une|le|la|les|blanc|noir|brun|gris|doré|orang|roux|rousse|rouge|tigré|tacheté|rayé|petit|grand|jeune|vieux|vieil|joli|beau|belle|mignon|'
          'adorable|gros|poilu|duveteux|sauvage|bleu|vert|jaune|rose|crème|argenté|sombre|clair|coloré|réel|et|avec|touffu',
    'id': 'ikan|mas|burung|beo|berwarna|cerah|anak|induk|seekor|sebuah|seorang|putih|hitam|cokelat|coklat|abu|abu-abu|emas|keemasan|oranye|jingga|merah|belang|bercak|bertotol|kecil|besar|muda|tua|lucu|'
          'anak|induk|cantik|imut|gemuk|berbulu|lebat|liar|biru|hijau|kuning|muda|krem|perak|gelap|terang|berwarna|nyata|bermata|berekor|bertelinga|dan|dengan|satu|dua',
    'ru': 'один|одна|одно|рыж|бел|чёрн|черн|сер|коричнев|золот|оранжев|красн|полосат|пятнист|маленьк|больш|молод|стар|мил|красив|пушист|толст|дик|голуб|'
          'зелён|зелен|жёлт|желт|розов|кремов|серебр|тёмн|темн|светл|ярк|цветн|настоящ|и|с|мохнат|лохмат',
    'uk': 'один|одна|одне|руд|біл|чорн|сір|коричнев|золот|помаранч|червон|смугаст|плямист|маленьк|велик|молод|стар|мил|гарн|пухнаст|товст|дик|блакитн|'
          'зелен|жовт|рожев|кремов|срібн|темн|світл|яскрав|барвист|справжн|і|з|кудлат',
    'tr': 'bir|iki|kızıl|beyaz|siyah|kahverengi|gri|altın|turuncu|kırmızı|çizgili|benekli|küçük|büyük|genç|yaşlı|sevimli|güzel|tüylü|şişman|vahşi|mavi|yeşil|'
          'kuyruklu|gözlü|japon|balığı|sarı|pembe|krem|gümüş|koyu|açık|renkli|gerçek|kabarık|ve|ile',
}
_ZH_MODIFIER_CHARS = '一二两兩三几幾这這那只匹头条隻頭條羽尾位的色大小老幼胖瘦毛绒絨短长長蓬松可爱可愛漂亮美丽美麗相间間雪纯純花斑纹紋点點条條' + '红紅黄黃蓝藍绿綠白黑灰棕橘橙粉紫金银銀褐米'


def _modifier_pattern():
    alternatives = []
    for language in ALL_LANGUAGES:
        for word in _MODIFIERS.get(language, '').split('|'):
            if word:
                extra = 0 if len(word) <= 2 else (2 if len(word) <= 4 else 4)
                alternatives.append(re.escape(word) + (r'\w{0,%d}' % extra if extra else ''))
    return re.compile('|'.join(sorted(set(alternatives), key=len, reverse=True)), re.IGNORECASE)


_MODIFIER_RE = _modifier_pattern()


def _compile(kind):
    return re.compile('|'.join(_fragment(language, table[kind]) for language, table in _WORDS.items() if kind in table), re.IGNORECASE)


_ANIMAL_RE, _BIRD_RE, _FISH_RE, _PERSON_RE, _GARMENT_RE = (_compile(kind) for kind in ('animal', 'bird', 'fish', 'person', 'garment'))
# Clothes and costumes the lists above do not spell out, and the shapes of Chinese ones ("一身白衣").
_MORE_GARMENT = re.compile(
    r'(?<!\w)(?:hanfu|wedding dress|bridal gown|tuxedo|bikini|swimsuit|swimwear|pajamas|pyjamas|spacesuit|space suit|toga|chainmail|'
    r'armou?r|plate mail|lab coat|gear|outfit|clothes|clothing|attire|garb|habit|sari|saree|cheongsam|hakama|poncho|sarong)(?!\w)'
    r'|汉服|漢服|婚纱|婚紗|唐装|唐裝|军装|軍裝|古装|古裝|睡衣|泳衣|泳装|比基尼|盔甲|铠甲|鎧甲|长衫|長衫|袈裟|道袍|披风|披風|白大褂|宇航服|太空服|礼服|禮服|[白黑红紅青蓝藍紫灰黄黃绿綠]衣|一身|衣|装|裝', re.IGNORECASE)
# Not a human body at all: a description of these gets no clothes added.
_NOT_HUMAN = re.compile(
    r'(?<!\w)(?:robots?|androids?|cyborgs?|snowm[ae]n|statues?|dolls?|puppets?|toys?|monsters?|ghosts?|aliens?|golems?|mannequins?|plush|'
    r'roboter|schneemann|statue|puppe|monster|geist|muñeco|muñeca|boneco|boneca|poupée|bonhomme de neige|boneka|robot|'
    r'робот|снеговик|статуя|кукла|монстр|привидение|лялька|сніговик|привид|kardan adam|heykel|bebek|canavar|hayalet)(?!\w)'
    r'|机器人|機器人|雪人|石头人|石頭人|玩偶|娃娃|怪物|幽灵|幽靈|外星|雕像|木偶|人偶|机甲|機甲|傀儡|僵尸|僵屍', re.IGNORECASE)

# Words before which the subject's phrase ends (a preposition, a conjunction, a relative), and the ones it may begin with.
_CUT = re.compile(
    r'(?<!\w)(?:with|in|on|at|of|and|who|that|which|while|holding|wearing|carrying|beside|next|near|from|by|without|'
    r'mit|auf|und|von|der|die|das|bei|'
    r'con|en|sobre|y|de|que|junto|'
    r'com|em|e|ao|'
    r'avec|à|dans|sur|et|du|des|qui|aux|'
    r'dengan|di|dan|yang|pada|dari|'
    r'с|со|в|на|и|у|из|рядом|з|із|і|поруч|'
    r'ile|ve)(?!\w)', re.IGNORECASE)
_ARTICLE = re.compile(
    r'^(?:a|an|the|one|two|three|some|ein|eine|einen|einem|der|die|das|un|una|uno|el|la|le|les|une|um|uma|o|a|os|as|seekor|sebuah|'
    r'seorang|se|bir|одна|один|одно|ця|цей|це|эта|этот|это)$', re.IGNORECASE)
_PIECE = re.compile(r'[,;:.!?()\[\]{}\n，、；：。！？（）【】]')
_CJK = re.compile(r'[\u3400-\u9fff]')
_CLASSIFIER_END = re.compile(r'(?:[只匹头条隻頭條羽尾位红紅黄黃蓝藍绿綠白黑灰棕橘橙粉紫花]|的)$')
_CLASSIFIER_START = re.compile(r'^\s*(?:[一二两兩三几幾这這那1-9]\s*)?[只匹头条隻頭條羽尾位]')
_ZH_VERB = re.compile(r'[着了过把被和跟与及给带养骑牵抱提举拿赶喂驯放抓打看爱乘坐在有]')
_ZH_COLOUR = re.compile(r'[红紅黄黃蓝藍绿綠白黑灰棕橘橙粉紫花]')
_YOUNG = r'(?:宝宝|寶寶|幼崽|崽|仔|们|們|儿|兒)?'
_ANIMAL_KINDS = ((BIRD, _BIRD_RE), (FISH, _FISH_RE), (ANIMAL, _ANIMAL_RE))
_NOUN_FIRST = ('es', 'pt', 'fr', 'id')   # "un zorro rojo": the noun comes first, so a first word of these languages counts
_NEVER = re.compile(r'(?!)')
_KINDS_CACHE = {}


def _kinds(languages):
    """(kind, pattern) pairs for the animal words of these languages (a pattern that never matches when there are none)."""
    key = tuple(languages)
    if key not in _KINDS_CACHE:
        names = (('bird', BIRD), ('fish', FISH), ('animal', ANIMAL))
        _KINDS_CACHE[key] = tuple(
            (kind, re.compile('|'.join(_fragment(language, _WORDS[language][name]) for language in key), re.IGNORECASE) if key else _NEVER)
            for name, kind in names)
    return _KINDS_CACHE[key]


def _first_kinds():   # read at each call: the switch ANIMAL_LANGUAGES may be changed
    return _kinds([language for language in _NOUN_FIRST if language in ANIMAL_LANGUAGES])


def _last_kinds():
    return _kinds([language for language in ANIMAL_LANGUAGES if language not in _NOUN_FIRST and language != 'zh'])


def _kind_of(words, patterns):
    """The kind whose list names exactly `words` (the whole of it)."""
    best = None
    for kind, pattern in patterns:
        found = pattern.fullmatch(words) if '(?<!' not in pattern.pattern else None
        if found is None:
            for match in pattern.finditer(words):
                if match.start() == 0 and match.end() == len(words):
                    found = match
                    break
        if found:
            best = kind if best is None else best
    return best


def _latin_subject(clause):
    """The kind of the animal that is the head of a Latin- or Cyrillic-script phrase, or None."""
    cut = _CUT.search(clause)
    if cut:
        clause = clause[:cut.start()]
    words = [word for word in clause.split() if word]
    # A participle after the first word starts what the subject does ("a kitten sleeping"), not what it is.
    for index, word in enumerate(words):
        if index and len(word) > 5 and word.lower().endswith('ing') and not _animal_word_anywhere(word):
            words = words[:index]
            break
    while words and _ARTICLE.match(words[0]):
        words = words[1:]
    words = words[:6]
    # A subject is a short phrase; a participle in front of its last word has someone doing something to it ("abraçando seu urso").
    if len(words) > 6 or any(re.search(r'(?:ando|endo|iendo|yendo|ing)$', word, re.IGNORECASE) and not _animal_word_anywhere(word) for word in words[:-1]):
        return None
    kind = _latin_head(words)
    return kind if kind and _only_modifiers(words) else None


def _only_modifiers(words):
    """Whether every word of the phrase but the animal's own is a number, colour, size, age, coat or "cute" word."""
    for word in words:
        word = word.lower().strip(".,;:!?()\"'")
        if not word or _animal_word_anywhere(word) or _MODIFIER_RE.fullmatch(word):
            continue
        return False
    return True


def _latin_head(words):
    odd = re.compile(r"['’]|-|_|\d|/")
    if words and not odd.search(words[-1]):   # a name written with a hyphen or 's is not a head
        for count in (1, 2):
            if len(words) >= count:
                kind = _kind_of(' '.join(words[-count:]), _last_kinds())
                if kind:
                    return kind
    if 0 < len(words) <= 4:   # nouns that follow their adjectives are first in Spanish, Portuguese, French and Indonesian
        for count in (1, 2):
            if len(words) >= count and not odd.search(words[0]):
                kind = _kind_of(' '.join(words[:count]), _first_kinds())
                if kind:
                    return kind
    return None


def _chinese_subject(clause):
    """The kind of the animal a Chinese phrase ends with ("一只橘色的猫", "小狐狸"), or None. A one-character name needs a
    classifier or 的 before it, so 罗马 and 虎牙 are not animals."""
    clause = clause.strip()
    for kind, pattern in _ANIMAL_KINDS:
        for match in re.finditer(r'(?:%s)%s$' % (_zh_alternatives(pattern), _YOUNG), clause):
            word = match.group()
            before = clause[:match.start()]
            if len(before) > 16:
                continue
            core = re.sub(_YOUNG + '$', '', word)
            if any(char not in _ZH_MODIFIER_CHARS for char in before):   # "骑手骑着一匹马", "外号叫老虎": a word that is not a modifier
                continue
            if (len(core) >= 2 or not before or _CLASSIFIER_END.search(before) or _CLASSIFIER_START.match(clause)
                    or (_ZH_COLOUR.search(before) and len(before) <= 3)):
                return kind
    return None


def _zh_alternatives(pattern):
    """The Chinese alternatives of a compiled list (they follow its Latin-script ones)."""
    return _ZH_ALTERNATIVES[pattern]


_ZH_ALTERNATIVES = {}
for _kind, _pattern in zip(('animal', 'bird', 'fish'), (_ANIMAL_RE, _BIRD_RE, _FISH_RE)):
    _ZH_ALTERNATIVES[_pattern] = _fragment('zh', _WORDS['zh'][_kind])


def subject_of(description, ask=None):
    """'person', 'animal', 'bird' or 'fish' for a description: a person unless the subject is an animal (see the module).
    `ask(description)`, a local prompt model's answer, is asked only when the lists find neither an animal subject nor a
    person word; it counts when it is one of SUBJECTS, and a failure or anything else leaves a person."""
    text = (description or '').strip()
    if not text or not ANIMAL_LANGUAGES:
        return PERSON
    if _PERSON_RE.search(text) or _GARMENT_RE.search(text) or _MORE_GARMENT.search(text):
        return PERSON
    clause = next((piece for piece in _PIECE.split(text) if piece.strip()), '')
    kind = None
    if _CJK.search(clause) and 'zh' in ANIMAL_LANGUAGES:
        kind = _chinese_subject(clause)
    if kind is None:
        kind = _latin_subject(_CJK.sub(' ', clause)) if re.search(r'[^\W\d_]', _CJK.sub(' ', clause)) else None
    if kind and not _then_a_person(text):
        return kind
    if ask is not None and not _animal_word_anywhere(text):
        try:
            answer = ask(text)
        except Exception:  # A model that fails is no model.
            answer = None
        if answer in SUBJECTS:
            return answer
    return PERSON


_LATER_PERSON = re.compile(r'^\s*(?:a|an|the|his|her|their)\s', re.IGNORECASE)


def _then_a_person(text):
    """A bare animal name followed by a phrase that starts with an article ("Bear, a huge biker") is a name, not an animal."""
    pieces = [piece for piece in _PIECE.split(text) if piece.strip()]
    first = pieces[0].split() if pieces else []
    return len(first) == 1 and not _CJK.search(pieces[0]) and not _ARTICLE.match(first[0]) and len(pieces) > 1 and bool(_LATER_PERSON.match(pieces[1]))


def _animal_word_anywhere(text):
    return any(pattern.search(text) for _, pattern in _ANIMAL_KINDS)


# Words that contain a clothes word without naming clothes ("服务员", "装修工人", "衣冠不整") or that say nothing is worn.
_NOT_CLOTHES = re.compile(r'服务|服務|装修|裝修|衣冠|衣着不|(?<!\w)(?:no|without)\s+(?:a\s+|any\s+)?(?:shirt|top|clothes|clothing)(?!\w)|shirtless|topless', re.IGNORECASE)


def wears_something(description):
    """Whether a description says what is worn (clothes, or a costume the lists know)."""
    text = _NOT_CLOTHES.sub(' ', description or '')
    return bool(_GARMENT_RE.search(text) or _MORE_GARMENT.search(text))


# Who has no body to dress: the first clause is nothing but a robot, a snowman or the like, with number words and plain adjectives
# beside it. Any other word means a person ("小美抱着娃娃", "a girl with a doll"): a robot in clothes is harmless, a child without
# the sentence is not.
_ZH_NOUN = '机器人|機器人|雪人|石头人|石頭人|玩偶|娃娃|布娃娃|怪物|幽灵|幽靈|外星人|雕像|木偶|人偶|机甲|機甲|傀儡|僵尸|僵屍'
_ZH_PLAIN = '生锈|生鏽|破旧|破舊|古老|老旧|老舊|巨大|巨型|小型|小小|可爱|可愛|友好|圆滚滚|圓滾滾|毛茸茸|金属|金屬|银|銀|红|紅|蓝|藍|绿|綠|黄|黃|黑|白|灰|金|橙|紫|粉|棕|旧|舊|老|大|小|高|矮|胖|木|石|铁|鐵'
_ZH = re.compile(r'^(?:[一二两兩三四五这這那]?[个個台臺只隻位尊座具头頭])?(?:(?:%s)色?的?)*(?:%s)$' % (_ZH_PLAIN, _ZH_NOUN))
_PLAIN = re.compile(r'(?i)^(?:' + '|'.join((
    'red|blue|green|yellow|black|white|grey|gray|silver|golden|brown|orange|purple|pink|small|little|big|large|tall|tiny|old|rusty|friendly|stone|wooden|metal|giant|cute|scary',
    'rot|blau|grün|gelb|schwarz|weiß|grau|silbern|klein|groß|alt|rostig|steinern|hölzern', 'roj[oa]|azul|verde|amarill[oa]|negr[oa]|blanc[oa]|gris|pequeñ[oa]|grande|viej[oa]|oxidad[oa]',
    'rouge|bleue?|verte?|jaune|noire?|blanche?|grise?|petite?|grande?|vieux|vieille|rouillée?', 'vermelh[oa]|amarel[oa]|pret[oa]|branc[oa]|cinza|pequen[oa]|velh[oa]|enferrujad[oa]',
    'merah|biru|hijau|kuning|hitam|putih|kecil|besar|tua|kayu|batu|besi', 'красн|син|зел[её]н|ж[её]лт|черн|бел|сер|рыж|маленьк|больш|стар|ржав|каменн|деревянн',
    'червон|зелен|жовт|чорн|біл|сір|руд|великий|велика|іржав|кам[’\']ян|дерев[’\']ян', 'kırmızı|mavi|yeşil|sarı|siyah|beyaz|gri|küçük|büyük|yaşlı|eski|paslı|taş|tahta')) + r')(?:e|en|er|es|em|s|ий|ый|ой|ая|яя|ое|ее|ые|ие|а|я|е|і|ій)?$')


def _head_is_not_human(text):
    clause = next((piece.strip() for piece in _PIECE.split(text) if piece.strip()), '')
    if _CJK.search(clause):
        return bool(_ZH.match(clause))
    cut = _CUT.search(clause)
    if cut:
        clause = clause[:cut.start()]
    words = [word for word in clause.split() if not _ARTICLE.match(word)]
    nouns = [word for word in words if _NOT_HUMAN.fullmatch(word)]
    return len(nouns) == 1 and all(word is nouns[0] or _PLAIN.match(word) for word in words)


def needs_everyday_clothes(description):
    """Whether a person drawn from this description gets the sentence that dresses them: every description drawn as a
    person (animals included while their words are off) except one whose head is a robot, a snowman and the like. The
    sentence agrees with any clothes the description names, so they are not looked for."""
    text = (description or '').strip()
    return bool(text) and subject_of(text) == PERSON and not _head_is_not_human(text)
