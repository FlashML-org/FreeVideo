"""What a character card's description is about: a person, a real animal (a four-legged animal, a bird, a fish), or a figure that is
neither (a robot, a toy, a cartoon, an object that walks and talks).

One judgement for the page and the engine (cast_views.page_views hands it to the page with the views). The default is a
person: a description is an animal only when its subject, the head word of its first phrase, is an animal ("a red fox with
a bushy tail", "一只橘色的猫", "Un zorro rojo con la cola esponjosa"), and nothing in it is a person's word, clothes, a
name given ("called", 叫...) or the words of a man who is also a beast (werewolf, 狼人). An animal word anywhere else
("a woman holding her cat", "扎马尾的姑娘", "fox eyes", "crow's feet") is not the subject. A mistake costs the picture the
card had before this judgement; the other way, a person drawn as an animal, would spoil the card, so a doubt is a person.

The words are the languages of the app's menus (English, Chinese simplified and traditional, German, Spanish, French,
Indonesian, Italian, Portuguese, Russian, Ukrainian, Turkish). The whole description has to be an animal's looks: "an old hare in the
workshop, oily overalls" names an animal in its first words and is a person. A set phrase for people ("black sheep",
"老狐狸") is a person too. What the words leave open is drawn as a person; it is not asked of a model.
"""
import re

from . import cast_figure_words, cast_style_words

# CREATURE: any other real animal, without four legs (a snake, a butterfly, an octopus). FIGURE: neither a person nor a real animal.
PERSON, ANIMAL, BIRD, FISH, CREATURE, FIGURE = 'person', 'animal', 'bird', 'fish', 'creature', 'figure'
SUBJECTS = (PERSON, ANIMAL, BIRD, FISH, CREATURE, FIGURE)
# What somebody may choose instead of the judgement (which animal it is still comes from the words).
CHOICES = (PERSON, ANIMAL)
# Said in the picture's words when a person is drawn from a description that names no clothes: it keeps the clothes the description
# gives, and otherwise asks for the outfit of the profession or role (an astronaut, a bride), everyday clothes when there is none.
WEAR_SENTENCE = 'The person wears the clothes given in this description; if none are given, the complete outfit of their profession or role, or everyday clothes. '

# Endings a word may take in each script (case, number): a word is whole, with one of these or none.
_ENDS = {
    'en': r'(?:s|es)?', 'de': r'(?:e|en|er|es|s|n)?', 'es': r'(?:s|es)?', 'pt': r'(?:s|es)?', 'fr': r'(?:s|x)?', 'id': r'', 'it': r'',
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
    'it': dict(
        animal='volpe|volpacchiotto|volpacchiotta|gatto|gatta|gattino|gattina|micio|micia|cane|cagnolino|cagnolina|cucciolo|cucciola|lupo|lupetto|lupacchiotto|orso|'
        'orsa|orsetto|orsacchiotto|coniglio|coniglietto|coniglietta|cervo|cerbiatto|cavallo|cavallino|pony|mucca|maiale|maialino|pecora|pecorella|agnello|'
        'agnellino|capra|capretta|tigre|tigrotto|leone|leonessa|leoncino|leopardo|ghepardo|elefante|elefantino|scimmia|scimmietta|panda|scoiattolo|procione|'
        'riccio|topo|topolino|ratto|criceto|lontra|tasso|asino|asinello|cammello|giraffa|zebra|canguro|koala|rana|tartaruga|tartaruga marina|lucertola|serpente|'
        'coccodrillo|dinosauro|drago|draghetto|toro|giumenta|puledro|vitello|vitellino|lince|cinghiale|bufalo|bisonte|ippopotamo|rinoceronte|gorilla|scimpanzé|'
        'bradipo|alpaca|rospo|camaleonte|iguana|labrador|husky|bulldog|barboncino|bassotto|levriero|castoro|furetto|mulo|puma|giaguaro|pantera|iena|donnola|'
        'istrice|marmotta|renna|capriolo|daino',
        bird='pappagallo|pappagallino|gufo|gufetto|aquila|falco|corvo|passero|cigno|anatra|papera|paperella|anatroccolo|pulcino|gallina|gallo|tacchino|pinguino|'
        'fenicottero|piccione|colomba|pavone|colibrì|uccello|uccellino|canarino|tucano|struzzo|cicogna|airone|gabbiano|cocorita|rondine|gazza|avvoltoio|'
        'pellicano|civetta|barbagianni|picchio|pettirosso',
        fish='pesce|pesciolino|carpa|squalo|salmone|cavalluccio marino|delfino|balena|tonno|orca|anguilla|pesce rosso|pesce pagliaccio|pesce palla',
        person='donna|uomo|bambina|bambino|ragazza|ragazzo|ragazzino|ragazzina|persona|gente|signore|signora|signor|signorina|anziano|anziana|giovane|capitano|cuoco|'
        'cuoca|chef|medico|dottore|dottoressa|maestro|maestra|professore|professoressa|un re|il re|regina|principe|principessa|cavaliere|mago|maga|strega|'
        'stregone|pirata|detective|investigatore|investigatrice|soldato|soldatessa|scienziato|scienziata|studente|studentessa|poliziotto|poliziotta|contadino|'
        'contadina|operaio|operaia|chiamato|chiamata|di nome|lupo mannaro|licantropo|antropomorfo|umanoide|fidanzata|fidanzato|sposa|sposo|padrone|padrona|'
        'proprietario|proprietaria|cacciatore|cacciatrice|cowboy|nonna|nonno|zia|zio|sorella|fratello|figlia|figlio|moglie|marito|adolescente|ballerina|'
        'ballerino|cantante|attore|attrice|monaco|monaca|suora|prete|marinaio|pilota|astronauta|guerriero|guerriera|eroe|eroina|imperatore|imperatrice|'
        'sconosciuto|mercante|pastore|pastorella|infermiera|infermiere|addestratore|addestratrice|domatore|domatrice|allevatore|allevatrice|veterinario|'
        'veterinaria|fantino|travestito|travestita',
        garment='indossa|indossando|vestito|vestita|abito|cappotto|giacca|camicia|gonna|pantaloni|uniforme|mantello|armatura|grembiule'),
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
               '保镖|保鏢|模特|水手|老板|老闆|护士|護士|司机|司機|保安|歌手|演员|演員|明星|网红|網紅|主播|博主|店主|快递|快遞|外卖|外賣|程序员|白领|白領|经理|經理|秘书|秘書|律师|律師|医生|醫生|老师|老師|教练|教練|选手|選手|黑客|駭客|特工|杀手|殺手|特种兵|特種兵|主人|妈|媽|爸|爷|奶|姐|妹|哥|弟|姑娘|女生|男生|女子|男子|奶奶|爷爷|大叔|阿姨|叔|姨|同学|小伙|美女|帅哥|剑客|侠|武士|新娘|新郎|老兵|将军|將軍|皇帝|公子|师|師|员|員|郎|妇|婦|翁|婆|僧|尼|道士',
        garment='穿|西装|西裝|外套|大衣|风衣|風衣|雨衣|夹克|夾克|衬衫|襯衫|衫|T恤|毛衣|卫衣|衛衣|马甲|馬甲|旗袍|校服|制服|工装|工裝|裙|裤|褲|牛仔|长袍|長袍|'
                '斗篷|围裙|圍裙|和服|盔甲|服'),
}


def _fragment(language, words):
    """The words of one language as one regular expression's alternatives."""
    words = sorted((word for word in words.split('|') if word), key=len, reverse=True)
    if language == 'zh':
        return '|'.join(re.escape(word) for word in words)
    return r'(?<!\w)(?:%s)%s(?!\w)' % ('|'.join(re.escape(word).replace(r'\ ', r'\s+') for word in words), _ENDS[language])


# More of them, for the simplest descriptions people type ("a big shaggy brown bear", "un petit cochon rose").
_MORE_WORDS = {
    'en': dict(animal='bull|stallion|mare|donkey|mule|ram|ewe|kid goat|fawn|stag|hare|chinchilla|gerbil|guinea pig|chipmunk|groundhog|raccoon|mole|terrier|'
                      'pug|collie|border collie|german shepherd|golden retriever|chihuahua|dalmatian|samoyed|malamute|greyhound|pomeranian|pitbull|spaniel|rottweiler|'
                      'akita|schnauzer|shih tzu|maine coon|ragdoll|shorthair|sphynx|tomcat|kitty|doggy|pup|hippopotamus|rhinoceros|coyote|jackal|hound|newt|salamander',
               bird='duckling|chick|hen|rooster|turkey|ostrich|pelican|stork|heron|crane|seagull|gull|woodpecker|kingfisher|magpie|blue jay|jay|finch|starling|vulture|'
                    'kiwi|lovebird|cockatiel|swallow|quail|pheasant|puffin|emu', fish='catfish|pufferfish|angelfish|swordfish|guppy|tuna|orca|eel|betta|betta fish'),
    'de': dict(animal='rehkitz|kitz|meeresschildkröte|tigerbaby|löwenbaby|bulle|stier|ochse|stute|hengst|fohlen|kalb|ferkel|kater|hündin|meerschweinchen|ratte|luchs|wildschwein|ziegenbock|widder|mops|labrador|husky|'
                      'pudel|dogge|terrier|rottweiler|bernhardiner|golden retriever|zicklein|biber|marder|wiesel|nashorn|nilpferd|gorilla|büffel|kröte|salamander|mäuschen|'
                      'häschen|hündchen|kätzchen|bärchen|elch|rentier|faultier|alpaka|lama|gecko|leguan|chamäleon',
               bird='entenküken|specht|storch|reiher|möwe|küken|entlein|truthahn|strauß|wellensittich|kakadu|amsel|meise|kohlmeise|rotkehlchen|elster|kranich|geier|uhu|star|zeisig|fink',
               fish='kugelfisch|hecht|thunfisch|aal|orca|wels|seepferd|kampffisch'),
    'es': dict(animal='cervatillo|tortuga marina|toro|yegua|potro|ternero|cerdito|lechón|corderito|ovejita|perrito|conejito|osito|ratoncito|cabrito|zorrito|lobito|lince|jabalí|búfalo|bisonte|'
                      'hipopótamo|rinoceronte|gorila|chimpancé|perezoso|alpaca|llama|sapo|camaleón|iguana|labrador|husky|bulldog|caniche|castor|hurón|cobaya|ardillita|'
                      'mula|asno|caimán|puma|jaguar|pantera|hiena|galgo|pastor alemán',
               bird='patito|pollito|pavo|avestruz|cigüeña|garza|gaviota|periquito|cacatúa|golondrina|urraca|buitre|pelícano|grulla|lechuza|carpintero|pajarito',
               fish='pececito|atún|orca|anguila|pez dorado|pez payaso|pez globo'),
    'pt': dict(animal='tartaruga marinha|touro|égua|potro|bezerro|leitão|porquinho|cordeirinho|ovelhinha|cachorrinho|coelhinho|ursinho|ratinho|cabrito|raposinha|lobinho|lince|javali|'
                      'búfalo|bisão|hipopótamo|rinoceronte|gorila|chimpanzé|preguiça|alpaca|lhama|camaleão|iguana|labrador|husky|buldogue|poodle|castor|furão|'
                      'capivara|onça|onça-pintada|jaguar|puma|pantera|hiena|jacaré|jabuti|mula|jumento|tamanduá|tatu|quati|vira-lata|bode|carneiro|lebre',
               bird='patinho|pintinho|peru|avestruz|cegonha|garça|gaviota|gaivota|periquito|cacatua|calopsita|andorinha|urubu|pelicano|passarinho|pica-pau|maritaca|tuiuiú',
               fish='peixinho|atum|orca|enguia|peixe-palhaço|peixe-boi|boto'),
    'fr': dict(animal='tortue marine|taureau|jument|poulain|veau|porcelet|agnelet|lapereau|ourson|souriceau|chevreau|renardeau|louveteau|lionceau|lynx|sanglier|buffle|bison|'
                      'hippopotame|rhinocéros|gorille|chimpanzé|paresseux|alpaga|lama|crapaud|caméléon|iguane|labrador|husky|bouledogue|caniche|castor|furet|belette|'
                      "cochon d'inde|faon|biche|lièvre|mule|teckel|beagle|matou|puma|jaguar|panthère|hyène|bouc|bélier|phoque|marmotte|élan|renne",
               bird='caneton|poussin|dinde|dindon|autruche|cigogne|héron|mouette|perruche|cacatoès|hirondelle|pie|vautour|pélican|grue|rouge-gorge|mésange|merle|pic vert|'
                    'martin-pêcheur|coucou', fish='poisson rouge|thon|orque|anguille|poisson-clown|brochet|silure'),
    'id': dict(animal='penyu|macan kumbang|anak rusa|banteng|kerbau|badak|kuda nil|gorila|simpanse|orang utan|orangutan|musang|bajing|marmut|trenggiling|kancil|kuda poni|macan|jaguar|puma|cheetah|'
                      'katak|kodok|cicak|tokek|bunglon|komodo|iguana|anak domba|anak kambing|anak sapi|anak singa|biawak|bison|alpaka|panda merah|kukang',
               bird='anak ayam|anak bebek|itik|kalkun|burung unta|bangau|camar|parkit|nuri|jalak|murai|kutilang|pelikan|walet|elang jawa|cendrawasih|puyuh',
               fish='ikan mas koki|ikan cupang|ikan badut|ikan buntal|lele|tuna|orca|belut|cupang|gurame|ikan lele|ikan hiu'),
    'ru': dict(animal='оленёнок|оленята|морская черепаха|бык|бычок|кобыла|жеребёнок|жеребенок|конь|телёнок|теленок|поросёнок|поросенок|козёл|козел|козлёнок|козленок|баран|медвежонок|волчонок|зайчонок|зайка|'
                      'зайчик|львёнок|львенок|тигрёнок|тигренок|мышка|мышонок|белочка|лисичка|рысь|кабан|лось|бобр|суслик|хорёк|хорек|горилла|шимпанзе|ленивец|альпака|лама|'
                      'носорог|бегемот|буйвол|жаба|хамелеон|игуана|такса|мопс|овчарка|лабрадор|пудель|бульдог|дворняга|щеночек|морская свинка|бурундук|куница|пума|пантера|ягуар',
               bird='дятел|аист|цапля|чайка|утёнок|утенок|цыплёнок|цыпленок|индюк|страус|синица|снегирь|ласточка|филин|пеликан|журавль|сорока|попугайчик|воробушек|птенец|какаду|канарейка',
               fish='щука|сом|тунец|косатка|угорь|рыба-клоун'),
    'uk': dict(animal='оленя|оленятко|морська черепаха|бик|бичок|кобила|лоша|теля|порося|козел|козеня|баран|ведмежа|ведмедик|вовченя|зайчик|зайченя|левеня|тигреня|мишка|мишеня|білочка|лисичка|'
                      'рись|кабан|лось|бобер|ховрах|тхір|горила|шимпанзе|лінивець|альпака|лама|носоріг|бегемот|буйвол|жаба|хамелеон|ігуана|такса|мопс|вівчарка|лабрадор|пудель|'
                      "бульдог|дворняга|песик|морська свинка|бурундук|куниця|борсук|пума|пантера|ягуар",
               bird='дятел|лелека|чапля|чайка|каченя|курча|індик|страус|синиця|снігур|ластівка|пугач|пелікан|журавель|сорока|папужка|горобчик|пташеня|какаду',
               fish='щука|сом|тунець|косатка|вугор|риба-клоун'),
    'tr': dict(animal='deniz kaplumbağası|boğa|kısrak|aygır|at|tay|buzağı|oğlak|yavru ayı|yavru aslan|yavru tavşan|yavru tilki|vaşak|yaban domuzu|bizon|manda|gergedan|su aygırı|goril|'
                      'şempanze|tembel hayvan|alpaka|lama|kara kurbağası|bukalemun|iguana|kangal|labrador|kaniş|bulldog|kunduz|gelincik|sansar|kobay|puma|panter|jaguar|sırtlan|'
                      'katır|koç|teke|geyik|ceylan|tekir', bird='civciv|ördek yavrusu|hindi|devekuşu|leylek|balıkçıl|martı|muhabbet kuşu|kırlangıç|saksağan|akbaba|pelikan|turna|ağaçkakan|bülbül|kumru|kakadu',
               fish='ton balığı|orka|palyaço balığı|turna balığı|yayın balığı'),
    'zh': dict(animal='大象|非洲象|亚洲象|亞洲象|小奶牛|灰狼|骏马|駿馬|雄狮|雄獅|海龟|海龜|犬|小犬|小熊|小狼|小马|小馬|小牛|小猴|小猴子|小象|小狮子|小獅子|小老虎|小熊猫|小熊貓|小松鼠|小刺猬|小刺蝟|小狐狸|金丝猴|金絲猴|花栗鼠|仓鼠|倉鼠|龙猫|龍貓|豚鼠|荷兰猪|荷蘭豬|獾|貂|雪貂|'
                      '羊驼|羊駝|绵羊|綿羊|小绵羊|小綿羊|公牛|奶牛|水牛|牦牛|犛牛|骡子|騾子|野猪|野豬|猎豹|獵豹|黑豹|猞猁|黑猩猩|猩猩|树懒|樹懶|河狸|驯鹿|馴鹿|梅花鹿|长臂猿|藏獒|边牧|邊牧|泰迪|比熊|博美|'
                      '拉布拉多|萨摩耶|薩摩耶|阿拉斯加|吉娃娃|斗牛犬|法斗|巴哥|腊肠犬|臘腸犬|橘猫|橘貓|三花猫|三花貓|布偶猫|布偶貓|英短|美短|暹罗猫|暹羅貓|波斯猫|波斯貓|加菲猫|狸花猫|狸花貓|变色龙|變色龍|壁虎|蟾蜍|癞蛤蟆',
               bird='小鸭子|小鴨子|小鸡|小雞|小鸭|小鴨|母鸡|母雞|公鸡|公雞|火鸡|火雞|鸵鸟|鴕鳥|丹顶鹤|丹頂鶴|仙鹤|仙鶴|白鹤|白鶴|白鹭|白鷺|海鸥|海鷗|啄木鸟|啄木鳥|翠鸟|翠鳥|喜鹊|喜鵲|小麻雀|小企鹅|小企鵝|虎皮鹦鹉|'
                    '虎皮鸚鵡|玄凤|玄鳳|八哥|画眉|畫眉|黄鹂|黃鸝|鹌鹑|鵪鶉|大雁|秃鹫|禿鷲', fish='小鱼|小魚|斗鱼|鬥魚|河豚|鳗鱼|鰻魚|鲤鱼|鯉魚|虎鲸|虎鯨|蓝鲸|藍鯨|孔雀鱼|孔雀魚|热带鱼|熱帶魚'),
}
for _language, _kinds_of in _MORE_WORDS.items():
    for _name, _words in _kinds_of.items():
        _WORDS[_language][_name] += '|' + _words


# The languages whose animal, bird and fish words are used. A language that does not pass the sentence tests is left out
# and its descriptions are drawn as people, as before this judgement; the person words are always read in every language.
ALL_LANGUAGES = ('en', 'zh', 'de', 'es', 'fr', 'id', 'it', 'pt', 'ru', 'tr', 'uk')
ANIMAL_LANGUAGES = ALL_LANGUAGES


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
    'it': 'un|uno|una|il|lo|la|bianc|nero|nera|grigi|marrone|dorat|argentat|arancion|rosso|rossa|rossicci|fulv|tigrat|macchiat|pezzat|maculat|striat|piccol|'
          'grande|gross|giovane|vecchi|bello|bella|carino|tenero|tenera|adorabil|cicciott|paffut|peloso|pelosa|soffic|morbid|selvatic|bicolore|tricolore|azzurr|blu|verde|'
          'giall|rosa|crema|beige|turches|viola|scuro|scura|chiaro|chiara|brillant|colorat|variopint|reale|adulto|adulta|e|con|molto|enorm|gigantesc|minuscol|'
          'magro|magra|snell|robust|muscolos|curios|giocos|arruffat|lanos|squamos|spinos|setos|lungo|lunga|lunghi|lunghe|corto|corta|corti|corte|rotond|tondo|'
          'tonda|albin|mesi|settiman|appuntit|pendent|folto|folta|folti|folte|riccio|riccia|alto|alta|basso|bassa|imponent|simpatic|buffo|buffa',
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
_MORE_MODIFIERS = {
    'en': 'one-eyed|wet|sea|african|asian|wrinkled|shimmering|sleek|elderly|long-haired|short-haired|shaggy|scruffy|enormous|gigantic|massive|slender|skinny|lean|muscular|graceful|playful|curious|grumpy|sleepy|chestnut|tan|'
        'beige|rusty|reddish|bluish|pale|patchy|dotted|tuxedo|marbled|scaly|feathered|feathery|spiky|spiny|wrinkly|floppy|pointy|'
        'very|extremely|bit|slightly|quite|month|months|week|weeks|its|albino|arctic|polar|scarlet|turquoise|mighty|dusty|glossy|'
        'plump|stocky|miniature|toy|mottled|speckled',
    'de': 'nass|geflecktes|meeres|silbern|spitz|faltig|wehend|orang|sehr|riesig|winzig|zottelig|struppig|dünn|dürr|kräftig|schlank|neugierig|verspielt|müde|rotbraun|rostrot|rötlich|beige|'
        'türkis|violett|gescheckt|gepunktet|gemustert|glänzend|glatt|lang|kurz|gewaltig|mächtig|scheu|pummelig|stachelig|schuppig|'
        'gefiedert|hellbraun|dunkelbraun|schneeweiß|pechschwarz|ganz|etwas|zwei|drei|schlappe|spitze|seine|ihre|mager|zahm|kräftig|'
        'monate|wochen|jahre|zottig',
    'es': 'muy|marin|brillant|rayad|afilad|arrugad|esbelt|platead|enorm|gigant|diminut|flac|delgad|robust|musculos|curios|juguet|grandot|castañ|pard|canel|turques|violet|morad|moteado|'
        'lanud|velloso|escamos|espinos|sedos|larg|cort|redond|regordet|rechonch|gord|san|albin|meses|semanas|brav|manso|lustros|'
        'puntiagud|caíd|tupid|ces|su|sus|dos|tres|rizad|rojiz|alt|baj|imponent|graciosa?',
    'pt': 'muito|marinh|brilhant|listrad|afiad|enrugad|pratead|pintad|cinzent|bem|enorm|gigant|minúscul|magr|esbelt|robust|musculos|curios|brincalh|castanh|pard|bege|canela|turques|violet|rox|'
        'pintad|manchad|lanud|escamos|espinhos|sedos|long|compri|curt|redond|rechonchud|gord|albin|meses|semanas|brav|mans|lustros|'
        'pontud|caíd|seu|sua|seus|suas|dois|duas|três|cachead|avermelhad|alt|baix|imponent|branquinh|pretinh|amarelinh|caramel',
    'fr': 'très|marin|élancé|ridé|pointu|argenté|rayé|bébé|tout|toute|énorme|immense|géant|minuscule|maigre|mince|robuste|musclé|curieu|joueu|beige|fauve|turquoise|violet|'
        'moucheté|laineu|écailleu|épineu|soyeu|long|court|rond|dodu|grassouillet|albinos|mois|semaines|majestueu|brillant|pointu|'
        'tombant|ses|son|sa|aux|deux|trois|frisé|roussâtre|haut|bas|imposant|blanche|noire|brune|grise|verte|petite|grande|grosse|'
        'vieille|jeune|bouclé|touffue|hirsute|costaud',
    'id': 'hantu|laut|ramping|tajam|keriput|cerah|lebar|sangat|besar|sekali|raksasa|mungil|kurus|langsing|kekar|penasaran|cokelat|coklat|kelabu|ungu|toska|bersisik|bersayap|'
        'bertanduk|berduri|berloreng|berjambul|berparuh|berkaki|halus|panjang|pendek|bulat|tebal|tipis|albino|bulan|minggu|tahun|'
        'jantan|betina|gagah|mengilap|runcing|terkulai|tiga|keriting|tinggi|gembul|gempal|bulunya|ekornya|telinganya|matanya|sayapnya|'
        'kampung|hutan|laut|totol|pucat|tuanya|bermoncong',
    'ru': 'син|морск|гибк|серебрист|морщинист|пятнист|очень|огромн|громадн|крошечн|худ|тощ|стройн|мускулист|любопытн|игрив|бур|бежев|палев|бирюзов|фиолетов|пёстр|пестр|чешуйчат|'
        'колюч|шёлковист|шелковист|длинн|коротк|кругл|упитанн|альбинос|месяц|недел|величествен|блестящ|остр|висяч|его|её|два|две|'
        'три|кудряв|рыжеват|высок|низк|мощн|крупн|мелк|сиамск|персидск|вислоух|косматы|дымчат|трёхцветн|трехцветн|крохотн|домашн|'
        'полярн|кудлат|лохмат',
    'uk': 'син|морськ|гнучк|сріблист|зморшкуват|плямист|дуже|величезн|громіздк|крихітн|худ|тонк|стрункий|мускулист|цікав|грайлив|бур|бежев|бірюзов|фіолетов|ряб|лускат|колюч|'
        'шовковист|довг|коротк|кругл|вгодован|альбінос|місяц|тижн|величн|блискуч|гостр|висяч|його|її|два|дві|три|кучеряв|рудуват|'
        'висок|низьк|могутн|крупн|дрібн|сіамськ|перськ|кошлат|димчаст|триколірн|домашн|полярн|старезн|малесеньк|маленьк',
    'tr': 'çok|deniz|gür|ince|yapılı|kırışık|dalgalı|derili|yüzgeçli|dev|kocaman|devasa|iri|minik|minicik|ufak|zayıf|sıska|ince|güçlü|kaslı|meraklı|oyuncu|boz|bej|kestane|mor|turkuaz|'
        'alacalı|pullu|dikenli|parlak|uzun|kısa|yuvarlak|tombul|albino|aylık|haftalık|görkemli|sivri|sarkık|üç|kıvırcık|kızılımsı|'
        'yüksek|heybetli|tekir|sokak|ev|kulaklı|bacaklı|kanatlı|boynuzlu|burunlu|yeleli|gagalı|postlu|kürklü|desenli|lekeli|beyazlı|'
        'siyahlı|yavru|yavrusu|kır|bembeyaz|simsiyah',
}
_ZH_MODIFIER_CHARS = '一二两兩三几幾这這那只匹头条隻頭條羽尾位的色大小老幼胖瘦毛绒絨短长長蓬松可爱可愛漂亮美丽美麗相间間雪纯純花斑纹紋点點条條' + '红紅黄黃蓝藍绿綠白黑灰棕橘橙粉紫金银銀褐米巨乎腿肥壮壯高矮圆圓胖嘟嘟滚滾雪浅淺深岁歲个個月半幼成年公母雌雄野家的很非常超特蓬乱亂卷软軟亮光滑眼睛耳朵茸茸迈邁鬃年'


def _modifier_pattern():
    alternatives = []
    for language in ALL_LANGUAGES:
        for word in (_MODIFIERS.get(language, '') + '|' + _MORE_MODIFIERS.get(language, '')).split('|'):
            if word:
                extra = 0 if len(word) <= 2 else (2 if len(word) <= 4 else 4)
                alternatives.append(re.escape(word) + (r'\w{0,%d}' % extra if extra else ''))
    alternatives.append('bel')   # "un bel gatto": with nothing more, as "Bell" is a name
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
    r'(?<!\w)(?:robots?|snowm[ae]n|statues?|dolls?|puppets?|toys?|monsters?|ghosts?|aliens?|golems?|plush|'
    r'roboter|schneemann|statue|puppe|monster|geist|muñeco|muñeca|boneco|boneca|poupée|bonhomme de neige|boneka|robot|'
    r'робот|снеговик|статуя|кукла|монстр|привидение|лялька|сніговик|привид|kardan adam|heykel|bebek|canavar|hayalet|statua|bambola|burattino|pupazzo(?: di neve)?|mostro|fantasma|spaventapasseri|alieno|giocattolo)(?!\w)'
    r'|机器人|機器人|雪人|石头人|石頭人|玩偶|娃娃|怪物|幽灵|幽靈|外星|雕像|木偶|人偶|机甲|機甲|傀儡|僵尸|僵屍', re.IGNORECASE)

# Words before which the subject's phrase ends (a preposition, a conjunction, a relative), and the ones it may begin with.
_CUT = re.compile(
    r'(?<!\w)(?:with|in|on|at|of|and|who|that|which|while|holding|wearing|carrying|beside|next|near|from|by|without|'
    r'mit|auf|und|von|der|die|das|bei|'
    r'con|en|sobre|y|de|que|junto|'
    r'com|em|e|ao|'
    r'dal|dalla|dallo|dai|dagli|dalle|col|coi|nel|nella|sul|sulla|che|senza|mentre|accanto|vicino|'
    r'avec|à|dans|sur|et|du|des|qui|aux|'
    r'dengan|di|dan|yang|pada|dari|'
    r'с|со|в|на|и|у|из|рядом|з|із|і|поруч|'
    r'ile|ve)(?!\w)', re.IGNORECASE)
_OF = re.compile(r'of|von|der|de|du|des|dari', re.IGNORECASE)
_OF_ITS_LOOKS = re.compile(
    r'\s+(?:\w+\s+)?(?:ojos|olhos|yeux|cola|cauda|queue|rabo|colores|cores|couleurs|pelo|pelaje|pelagem|poil|pelage|orejas|orelhas|oreilles|patas|pattes|'
    r'manchas|rayas|listras|rayures|plumas|penas|plumes)(?!\w)', re.IGNORECASE)
_ARTICLE = re.compile(
    r'^(?:a|an|the|one|two|three|some|ein|eine|einen|einem|der|die|das|un|una|uno|il|lo|el|la|le|les|une|um|uma|o|a|os|as|seekor|sebuah|'
    r'seorang|se|bir|одна|один|одно|ця|цей|це|эта|этот|это)$', re.IGNORECASE)
_PIECE = re.compile(r'[,;:.!?()\[\]{}\n，、；：。！？（）【】]')
_CJK = re.compile(r'[\u3400-\u9fff]')
_CLASSIFIER_END = re.compile(r'(?:[只匹头条隻頭條羽尾位红紅黄黃蓝藍绿綠白黑灰棕橘橙粉紫花]|的)$')
_CLASSIFIER_START = re.compile(r'^\s*(?:[一二两兩三几幾这這那1-9]\s*)?[只匹头条隻頭條羽尾位]')
_ZH_VERB = re.compile(r'[着了过把被和跟与及给带养骑牵抱提举拿赶喂驯放抓打看爱乘坐在有]')
_ZH_COLOUR = re.compile(r'[红紅黄黃蓝藍绿綠白黑灰棕橘橙粉紫花]')
_YOUNG = r'(?:宝宝|寶寶|幼崽|崽|仔|们|們|儿|兒)?'
_ANIMAL_KINDS = ((BIRD, _BIRD_RE), (FISH, _FISH_RE), (ANIMAL, _ANIMAL_RE))
_NOUN_FIRST = ('es', 'pt', 'fr', 'id', 'it')   # "un zorro rojo": the noun comes first, so a first word of these languages counts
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


# In Turkish an animal's word straight before a part of the body tells what a person looks like ("ceylan gözlü", gazelle-eyed).
_TURKISH_LIKENESS = re.compile(r'(?<!\w)(?:%s)\s+\w+l[ıiuü](?!\w)' % '|'.join(re.escape(word) for word in sorted(
    '|'.join(_WORDS['tr'][kind] for kind in ('animal', 'bird', 'fish')).split('|'), key=len, reverse=True)), re.IGNORECASE)


def _latin_subject(clause):
    """The kind of the animal that is the head of a Latin- or Cyrillic-script phrase, or None."""
    cut = _CUT.search(clause)
    if cut:
        if _OF.fullmatch(cut.group()) and not _OF_ITS_LOOKS.match(clause[cut.end():]):
            return None   # "El lobo de mar", "the wolf of Wall Street", but "un gato de ojos verdes"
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
    if not _only_modifiers(words) or _TURKISH_LIKENESS.search(' '.join(words)):
        return None
    return _latin_head(words) or _one_animal(words)


def _one_animal(words):
    """The kind of the only animal's word among adjectives on both sides of it ("un petit cochon rose")."""
    kinds = [kind for word in words for kind, pattern in _kinds(tuple(name for name in ANIMAL_LANGUAGES if name != 'zh')) if pattern.fullmatch(word)]
    return kinds[0] if len(kinds) == 1 else None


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


# Words for a woman or a rough man that stay so with an adjective before them ("uma linda gata").
_STILL_PEOPLE = frozenset('gata gatinha cachorra zorra loba perra piranha козёл козел öküz'.split())


def _is_a_saying(clause):
    """Whether the phrase is a set phrase for people, or one with a word or two in front ("старый морской волк")."""
    # What follows "with", "mit", "con" is not the phrase itself ("a silver fox with blue eyes").
    for phrase in [clause] + [clause[:cut.start()] for cut in _CUT.finditer(clause)]:
        words = phrase.split()
        for start in range(min(3, len(words))):
            rest = words[start:]
            if _SAYING.fullmatch(' '.join(rest)) and (start == 0 or len(rest) > 1 or rest[0].lower() in _STILL_PEOPLE):
                return True
    return False


def subject_of(description):
    """One of SUBJECTS for a description: a person unless its words say it is something else (see the module and figure_of)."""
    description = _close_up(description)
    kind = _person_or_animal(description)
    if kind == PERSON:
        return FIGURE if figure_of(description) else PERSON
    return FIGURE if _is_drawn(description) or _named(description) else kind   # a cartoon bear is no photograph of a bear


def _close_up(description):
    """The words with one plain space between them (a line's end stays one): every search below would try a long run of blanks
    from each of them anew, and a name of two words copied from a web page may hold another kind of space."""
    description = re.sub(r"(?i)(?<![\w'’])un['’](?=\w)", lambda run: run[0][:2] + ' ', description or '')   # "un'aquila"
    return re.sub(r'\s+', lambda run: '\n' if '\n' in run[0] else ' ', description)


# "Young" is a person's own word in some languages ("una joven", "genç"), and an animal's age beside its name.
_YOUNG_WORD = re.compile(r'(?<!\w)(?:joven|jovem|jeune|giovane|junge[rs]?|молод(?:ой|ая|ое|ий|а)|genç)(?!\w) ?', re.IGNORECASE)
_ZH_YOUNG_WORD = re.compile(r'^((?:[一二两兩这這那]\s*)?[只匹头隻頭羽尾])(?:很|非常)?(?:年轻|年輕)的?')
_COUNTED_ONE = re.compile(r'^(?:une?|una|uma|ein[er]?)\s|(?<!\w)bir(?!\w)', re.IGNORECASE)
# With "young" before them these are ambitious young men.
_YOUNG_MEN = re.compile(r'(?<!\w)giovane (?:lupo|leone|squalo)|(?<!\w)jeunes? (?:loup|coq|lion|poulain|requin|premier)|(?<!\w)junger? (?:hüpfer|hund|hirsch|wilder)|(?<!\w)genç (?:bir )?(?:aslan|kurt)(?!\w)', re.IGNORECASE)


def _without_young(said):
    """The first phrase without the word for young, where it can only tell an animal's age: one animal, counted ("un jeune chat
    roux", "一只年轻的橘猫") or in a coat's colour and more ("молодой рыжий кот"). Else, and where the animal's word may be a
    name ("молодой Лев") or a set phrase for people, the phrase as it is."""
    if _ZH_YOUNG_WORD.match(said):
        plain = _ZH_YOUNG_WORD.sub(r'\1', said)
        return said if _is_a_saying(plain) else plain
    if len(_YOUNG_WORD.findall(said)) != 1 or _YOUNG_MEN.search(said):
        return said
    plain = _YOUNG_WORD.sub('', said).strip()
    words = plain.split()
    if not (_COUNTED_ONE.search(said) or len(words) > 1) or not _simple_subject(plain) or _is_a_saying(plain):
        return said
    german = words[0].lower().startswith('ein')   # its nouns are all written with a capital
    if any(word.lower() in _STILL_PEOPLE for word in words) or not german and any(word[0].isupper() for word in words[1:]):
        return said
    return plain


def _person_or_animal(description):
    """A person unless the whole of the description is about an animal."""
    text = (description or '').strip()
    if not text or not ANIMAL_LANGUAGES:
        return PERSON
    said = next((piece.strip() for piece in _PIECE.split(text) if piece.strip()), '')
    if _named_after_an_animal(said) or _is_a_saying(said) and not _ANIMAL_LOOKS.search(text):
        return PERSON
    if (aged := _without_young(said)) != said:
        said, text = aged, text.replace(said, aged, 1)
    text = _plain_words(text)
    if _PERSON_RE.search(_CUB.sub(' ', _POSSESSIVE.sub(' ', text))) or _GARMENT_RE.search(text) or _MORE_GARMENT.search(text):
        return PERSON
    pieces = [piece.strip() for piece in _PIECE.split(text) if piece.strip()]
    clause = pieces[0] if pieces else ''
    kind = _simple_subject(clause)
    if not kind or _then_a_person(text) or not _only_its_looks(pieces, bool(_BREED.fullmatch(said) or _CJK.search(said) and not _CLASSIFIER_START.match(said))):
        return PERSON
    if not _ANIMAL_LOOKS.search(text) and len(pieces) > 1 and (_bare_name(said) or _ALSO_PEOPLE.fullmatch(said)):
        return PERSON
    return CREATURE if _NO_LEGS.search(clause) else kind


# Names that hold another animal's word: a snail is no cow (蜗牛), a wolf spider no wolf, an octopus no fish (章鱼). They are looked for
# before the kinds' own words, and only once somebody chose an animal; the judgement does not read them.
_OTHER_NAMES = re.compile(
    r'(?<!\w)(?:ant ?lions?|(?:\w+ )?(?:beetles?|spiders?(?! monkey)|moths?|fly|flies|crabs?|bugs?)|sea (?:lions?|cows?|elephants?|leopards?|urchins?|slugs?)|'
    r'(?:elephant |leopard |harp )?seals?|walrus(?:es)?|(?:fruit |vampire )?bats?|'
    r'hormigas? le[oó]n|arañas? lobo|ciervos? volantes?|(?:le[oó]n(?:es)?|lobos?|elefantes?|leopardos?|vacas?|erizos?) marin[oa]s?|erizos? de mar|'
    r'araignées?[- ]loups?|cerfs?[- ]volants?|(?:lions?|éléphants?|léopards?|vaches?) de mer|phoques?|chauves?[- ]souris|'
    r'formica leone|ragno lupo|cervo volante|(?:leone|elefante|leopardo) marino|riccio di mare|ragno|pipistrello|'
    r'(?:singa|anjing|gajah|macan tutul|sapi|landak) laut|'
    r'formigas?[- ]leão|aranhas?[- ]lobo|(?:leão|leões|lobos?|elefantes?|leopardos?)[- ]marinhos?|peixes?[- ]boi|ouriços?[- ]do[- ]mar|'
    r'муравьин\w+ ль?[ев]\w*|паук\w*|жук\w*|морск\w+ (?:лев|льв|кот|слон|леопард|коров|[её]ж)\w*|летуч\w+ мыш\w*|'
    r'eşek arı\w*|aslan karınca\w*|\w+ (?:böceğ|örümceğ)\w*|deniz (?:aslan|fil|leopar|ineğ)\w*|'
    r'мурашин\w+ лев\w*|павук\w*|морськ\w+ (?:лев|кот|слон|леопард|коров|їжак)\w*|летюч\w+ миш\w*)(?!\w)|'
    r'[蜗蝸]牛|天牛|[马馬熊黄黃胡蜜]蜂|虎[头頭]蜂|[龙龍]?[虾蝦](?!虎)|(?:章|八爪|[鱿魷墨鲍鮑]|娃娃|甲)[鱼魚]|海[狮獅豹象牛狗兔]|象鼻[虫蟲]|水熊[虫蟲]|[蚂螞][蚁蟻]|'
    r'[蚁蟻][狮獅]|狼蛛|蜘蛛|[马馬][陆陸]|鼠[妇婦]|虎甲|牛虻|[马馬][蝇蠅]', re.IGNORECASE)
# The same for a fish called by another animal's word (狮子鱼, 虎鲨, "sea horse").
_FISH_NAMES = re.compile(
    r'(?<!\w)(?:(?:tiger|bull|zebra|leopard|lion|dragon|parrot|elephant)[- ]?(?:fish|sharks?)|sea horses?|chevaux de mer|cheval de mer|kuda laut|deniz at[ıi]\w*)(?!\w)|'
    r'(?:[狮獅]子|[虎狗猫貓熊象兔狼鼠蛇燕]|斑?[马馬]|[龙龍]|[鸡雞]|[鹦鸚][鹉鵡]|蝴蝶)[鱼魚鲨鯊鳗鰻]', re.IGNORECASE)
_ZH_HEAD = re.compile(r'^[^，。；、,.;\n]*的([^，。；、,.;\n]+)')


def _named_kind(text):
    """The kind of the animal these words name first, or None."""
    kinds = ((CREATURE, _OTHER_NAMES), (CREATURE, _NO_LEGS), (FISH, _FISH_NAMES), *_ANIMAL_KINDS)
    found = [(match.start(), kind) for kind, pattern in kinds for match in [pattern.search(text)] if match]
    return min(found, key=lambda row: row[0])[1] if found else None   # the first of `kinds` where two start together


def chosen_subject(description, choice=None):
    """One of SUBJECTS: `choice` (one of CHOICES) when somebody made one, else the judgement. For a chosen animal the words only
    say which kind it is, or that it is a figure; when they name none it is a CREATURE, whose prompt says nothing of parts it may not have."""
    if choice is None:
        return subject_of(description)
    if choice not in CHOICES:
        raise ValueError('invalid_request')
    if choice == PERSON:
        return PERSON
    description = _close_up(description)
    # A cartoon bear, a robot dog, "a cat, anime style" and a wooden fox are still drawn, not photographed.
    if subject_of(description) == FIGURE or cast_style_words.drawn(description, (_ANIMAL_RE, _BIRD_RE, _FISH_RE)):
        return FIGURE
    return animal_kind(description)


def animal_kind(description):
    """ANIMAL, BIRD, FISH or CREATURE for a description somebody said is an animal."""
    text = _plain_words(_close_up(description).strip())
    # In Chinese what it is comes after what is said of it: "爱吃鱼的猫" is a cat.
    head = _ZH_HEAD.match(text)
    return (head and _named_kind(head.group(1))) or _named_kind(text) or CREATURE


# Parts only an animal has: after a bare animal's word they say it is no name ("小狐狸，尾巴很大").
_ANIMAL_LOOKS = re.compile(
    r'(?<!\w)(?:tail|paws?|muzzle|beak|whiskers|hoo(?:f|ves)|antlers|fins?|feathers|schwanz|pfoten?|schnauze|schnabel|federn|cola|patas|hocico|pico|plumas|'
    r'queue|pattes|museau|bec|plumes|cauda|rabo|focinho|bico|penas|coda|zampe|muso|becco|piume|artigli|collare|ekor|cakar|moncong|paruh|bulu|хвост\w*|лап\w*|морд\w*|клюв\w*|хв[оі]ст\w*|дзьоб\w*|'
    r'kuyruk\w*|kuyruğu|pati\w*|gaga\w*|tüylü|collar|halsband|coleira|ошейник\w*|нашийник\w*|tasma\w*)(?!\w)|尾巴|项圈|項圈|铃铛|鈴鐺|耳朵耷拉|爪子|皮毛|毛茸茸|羽毛|鳞片|鱗片|四条腿|四條腿', re.IGNORECASE)
# The same, and what people have too (eyes, ears): beside a phrase that is an animal's it is the animal's.
_LOOKS = re.compile(
    r'(?<!\w)(?:eye[sd]?|ears?|eared|fur|furred|coat|legs?|nose|neck|mane|belly|wings?|stripes?|spots?|markings|scales?|horns?|auge\w*|\w*äugig\w*|ohr\w*|fell|'
    r'\w*beinig\w*|beine?n?|nase|mähne|bauch|flügeln?|streifen|flecken|hörner\w*|ojos?|orejas?|pelo|pelaje|hocico|melena|alas?|rayas|manchas|cuernos|olhos?|orelhas?|'
    r'pelagem|juba|asas?|listras|chifres|yeux|œil|oreilles?|poils?|pelage|crinière|ailes?|rayures|taches|cornes|mata|telinga|kaki|sayap|surai|tanduk|loreng|belang|'
    r'occhi|occhio|orecchie|orecchio|pelliccia|naso|collo|criniera|strisce|macchie|corna|pancia|le ali|zanne|proboscide|squame|pinne|guscio|'
    r'глаз\w*|уш\w*|ух\w*|шерст\w*|грив\w*|крыл\w*|ног\w*|нос\w*|рог\w*|вух\w*|вуш\w*|оч\w*|шерсть|крил\w*|ніг\w*|ног\w*|göz\w*|kulak\w*|kulağ\w*|tüy\w*|'
    r'kanat\w*|yele\w*|bacak\w*|burn\w*|boynuz\w*|colores|cores|couleurs|skin|blaze|shell|stacheln|trunk|tusks?|haut|mähne|flossen?|schlappohren|rüssel|stoßzähne\w*|crin|piel|aletas?|trompa|colmillos|crina|pele|barbatanas?|presas|peau|nageoires?|voile|trompe|défenses|kulit|berkulit|sirip|bersirip|bersayap|bersurai|bertanduk|berekor|matanya|belalai|gading|кож\w*|плавник\w*|хобот\w*|бивн\w*|шкір\w*|плавц\w*|хобот|бивн\w*|deri\w*|yüzgeç\w*|hortum\w*|yele\w*)(?!\w)|眼(?![镜鏡影线線])|耳(?![环環机機钉釘坠墜])|毛(?![衣衫巾笔筆])|翅|(?<![主配])角(?!色)|鬃|腿(?!长|長)|鼻(?!环|環|钉|釘)|花纹|花紋|斑|条纹|條紋|尾|嘴(?!甜|硬|碎|贫|貧)|肚|[头頭](?![发髮盔巾像牌])|胸(?!肌|针|針)|背(?![心包着著])|牙(?![套医醫])|皮(?![衣肤膚鞋带帶夹夾])|鳍|鰭|鳞|鱗', re.IGNORECASE)
_NO_LEGS = re.compile(
    r'(?<!\w)(?:snakes?|cobras?|pythons?|vipers?|schlangen?|kobras?|serpientes?|culebras?|víboras?|serpentes?|cobras?|jiboias?|serpents?|couleuvres?|vipères?|vipera|biscia|pitone|'
    r'ular|зме[яиюей]+|кобр\w*|змі[яюїей]+|yılan\w*)(?!\w)|蛇|蟒', re.IGNORECASE)


_LINK = re.compile(r"(?:an?|the|its|his|her|has|very|one|two|four|all|over|its|ein|eine|einen|einem|einer|die|der|das|den|dem|am|im|sein|seine|ihre?|sehr|un|una|unos|unas|el|la|los|las|su|sus|muy|il|lo|gli|suo|sua|molto|une|le|les|l|son|sa|ses|"
                   r"très|tout|toute|um|uma|o|os|as|seu|sua|muito|yang|dan|dengan|di|bir|ve|çok|и|с|со|на|у|із|зі|з|та|й|і|его|её|ее|його|її)", re.IGNORECASE)
# A Chinese phrase is an animal's looks when the whole of it is: "尾巴很大", "白色的爪子", "四条腿". One character of a body's part is not
# enough ("光头", "双眼皮", "嘴角有痣", "胸前挂着相机" are people's).
_ZH_PART = (r'(?:眼睛|双眼|雙眼|眼珠|眼|耳朵|双耳|雙耳|耳尖|耳|大尾巴|尾巴|尾羽|尾鳍|尾鰭|尾尖|尾|羽毛|绒毛|絨毛|鬃毛|皮毛|毛发|毛髮|被毛|卷毛|长毛|長毛|短毛|毛|翅膀|双翅|雙翅|翅|爪子|爪|'
            r'短腿|后腿|後腿|前腿|四肢|四条腿|四條腿|腿|鼻子|鼻头|鼻頭|鼻尖|鼻|花纹|花紋|斑点|斑點|斑纹|斑紋|斑|条纹|條紋|虎斑|肚皮|肚子|背部|后背|後背|背|胸口|胸脯|胸|的头|的頭|头顶|頭頂|脖子|'
            r'嘴巴|长嘴|長嘴|尖嘴|嘴|喙|牙齿|牙齒|獠牙|象牙|犄角|羊角|鹿角|双角|雙角|角|鳞片|鱗片|鳞|鱗|鱼鳍|魚鰭|鳍|鰭|胡须|鬍鬚|壳|殼|冠子|冠|项圈|項圈|铃铛|鈴鐺|蹄子|蹄)')
_ZH_LOOK_WORDS = (r'(?:相间|相間|下垂|耷拉|着|著|竖|豎|立|翘|翹|弯|彎|卷卷|蓬松|蓬鬆|有|带|帶|戴|长满|長滿|覆盖|覆蓋|像薄纱|像薄紗|和|与|與|是|又|比较|比較|只有|两只|兩隻|一只|一隻|一对|一對|一双|一雙|一条|一條|半只|张开|張開|'
                  r'闪亮|閃亮|发亮|發亮|锋利|鋒利|细|細|粗|尖|厚|薄|密|浓|濃|直|扁|宽|寬|窄|透明|全身|浑身|渾身|通体|通體|身体|身體|身上|体型|體型|身子)')
_ZH_PART_RE = re.compile(_ZH_PART)
_ZH_WORDS = frozenset(_ZH_PART[3:-1].split('|')) | frozenset(_ZH_LOOK_WORDS[3:-1].split('|')) | frozenset(_ZH_MODIFIER_CHARS)
_ZH_LONGEST = max(map(len, _ZH_WORDS))
_ZH_PEOPLE = re.compile(r'光[头頭]|[平寸圆圓][头頭]|[双雙单單][眼]?皮|眼皮|[长長]腿$|^腿[很]?[长長]|[黑白]发|[黑白]髮|嘴角|眼角|丸子头|丸子頭|爆炸头|爆炸頭|锅盖头|鍋蓋頭|脏辫|髒辮|痣|雀斑|酒窝|酒窩|纹身|紋身|刘海|劉海|耳洞|牙套|矫正|矯正|胡茬|鬍渣')


def _zh_looks(part):
    part = part.strip()
    if _ZH_PEOPLE.search(part):
        return False
    if not _ZH_PART_RE.search(part):
        return all(char in _ZH_MODIFIER_CHARS for char in part)
    # Walked from left to right, in time that grows with the length: the words overlap ("长毛", "长" and "毛"), and one pattern for the whole
    # phrase tries every way of cutting it.
    ends = {0}
    for at in range(len(part)):
        if at in ends:
            ends.update(at + length for length in range(1, _ZH_LONGEST + 1) if part[at:at + length] in _ZH_WORDS)
    return len(part) in ends


def _latin_looks(part):
    """Whether every word of a phrase is a part of the body, a colour, a size and the like, and not only one of them ("broken nose, two rings")."""
    words = [word for word in re.split(r'[\s/&]+', part) if re.search(r'\w', word)]
    return all(_LOOKS.fullmatch(word) or _ANIMAL_LOOKS.fullmatch(word) or _LINK.fullmatch(word) or _only_modifiers([word]) for word in words)


def _only_its_looks(pieces, bare=False):
    """Whether everything said is an animal's looks. "An old hare in the workshop, oily overalls" and "a real owl, up until
    four" name an animal in their first words and are people, so anything else that is said makes it a person.
    After a name with no "a" or "一只" before it (`bare`) the whole of each phrase has to be looks, as it may be somebody's."""
    for index, piece in enumerate(pieces):
        parts, start = [], 0
        for cut in _CUT.finditer(piece):
            parts.append(piece[start:cut.start()])
            start = cut.end()
        parts.append(piece[start:])
        for place, part in enumerate(parts):
            if not part.strip() or (index == 0 and place == 0):   # the subject itself: _simple_subject has read it
                continue
            if _CJK.search(part):
                if not (_zh_looks(part) if bare else not _ZH_PEOPLE.search(part) and (_LOOKS.search(part) or _ANIMAL_LOOKS.search(part) or all(char in _ZH_MODIFIER_CHARS for char in part.strip()))):
                    return False
            elif not (_latin_looks(part) if bare else _LOOKS.search(part) or _ANIMAL_LOOKS.search(part) or _only_modifiers(part.split())):
                return False
    return True


# Indonesian says "child" for an animal's young ("anak anjing", a puppy).
_CUB = re.compile(r'(?<!\w)anak(?=\s+(?:anjing|kucing|ayam|bebek|domba|kambing|sapi|singa|kuda|harimau|beruang|rubah|kelinci|gajah|burung)(?!\w))', re.IGNORECASE)
# Set phrases for people that are nothing but an animal's word and an adjective.
_SAYING = re.compile(
    r"(?:(?:an?|the|eine?|der|die|das|une?|le|la|el|las?|uma?|os?|si|bir|一?[只隻个個])\s*)?(?:"
    r"um galinha|(?:a )?chick|black panther|медведь на ухо наступил|jack russell|saint bernard|frenchie|yorkie|guinea pig|conejillo de indias|土狗|二哈|小奶[猫貓]|sea (?:wolf|dog)|seebär|seewolf|lobo marin(?:o|ho)|loup marin|морской волк|морський вовк|deniz kurdu|black sheep|white crow|(?:old|sly|cunning|silver) fox|big fish|dark horse|fat cat|old (?:goat|bat|crow|dog|bull|hen|cow|buffalo|bird)|little monkey|cheeky monkey|(?:real|filthy|dirty) pig|"
    r"(?:real|total) chicken|(?:dirty|old) rat|wild cat|young buck|lone wolf|old bear|big bear|"
    r"alte[rs]? (?:hase|fuchs|esel|wolf|bock|bär|affe|ziege)|schwarze[s]? schaf|bunte[r]? hund|(?:graue|kleine) maus|kleine[r]? frosch|falsche schlange|dumme (?:kuh|gans)|"
    r"toller hecht|blinde[s]? huhn|lahme ente|dumme[r]? esel|(?:schlaue[r]? )fuchs|(?:arme[s]? )(?:schwein|hund|tier)|(?:junge[r]? )(?:hüpfer|hund|hirsch)|"
    r"oveja negra|(?:pez )gordo|(?:zorr[oa]|lob[oa]|perr[oa]|gat[oa]|toro|mono) viej[oa]|viej[oa] (?:zorr[oa]|lob[oa]|perr[oa])|gat[oa] salvaje|zorra|perra|un gallina|loba|mosca|"
    r"pecora nera|mosca bianca|lupo di mare|lupo solitario|pesce grosso|gatta morta|gattamorta|topo di biblioteca|oca giuliva|brutto anatroccolo|"
    r"vecchi[oa] (?:volpe|lupo|leone|gufo|orso|cane|gatto|gatta|gallina|capra|scimmia|topo)|(?:volpe|lupo|leone|gufo|orso|gatto|gatta|gallina|capra) vecchi[oa]|"
    r"mouton noir|(?:vieu[xl]|vieil|vieille) (?:loup|renard|singe|ours|chouette|chameau|cheval|bique|chèvre|chat|chien)|(?:petit|gros|sale) (?:rat|poulet|poisson|cochon|ours|chat|loup)|jeune loup|"
    r"petite souris|grosse vache|chaud lapin|drôle d'oiseau|"
    r"ovelha negra|raposa velha|velha raposa|lobo velho|velho lobo|peixe grande|macaco velho|cobra criada|gata|gatinha|cachorra|piranha|"
    r"kambing hitam|(?:serigala|rubah|buaya|jago|macan|singa) tua|kuda hitam|"
    r"белая ворона|(?:старый|старая|хитрый|хитрая|матёрый|матерый) (?:волк|лис|лиса|козёл|козел|осёл|осел|конь|лошадь|ворон|пёс|пес|медведь)|серая мыш[ьк]а?|тёмная лошадка|мокрая курица|"
    r"паршивая овца|козёл|козел|зайка|котик|рыбка|птичка|"
    r"біла ворона|(?:старий|стара|хитрий|хитра) (?:вовк|лис|лисиця|козел|осел|кінь|пес|ведмідь)|сіра миш(?:а|ка)|темна конячка|мокра курка|паршива вівця|козел|"
    r"зайчик|котик|рибка|пташка|"
    r"kara koyun|(?:yaşlı|eski|kurnaz|yalnız) (?:kurt|tilki|aslan)|aslanım|öküz|"
    r"老狐狸|小狐狸|黑马|黑馬|白眼狼|大灰狼|小绵羊|小綿羊|老黄牛|老黃牛|老牛|老马|老馬|千里马|千里馬|金丝雀|金絲雀|白天鹅|白天鵝|黑天鹅|黑天鵝|小燕子|小野猫|小野貓|小奶狗|小狼狗|丑小鸭|醜小鴨|母老虎|"
    r"铁公鸡|鐵公雞|菜鸟|菜鳥|老鸟|老鳥|笨鸟|笨鳥|金毛狮王|金毛獅王)", re.IGNORECASE)
_POSSESSIVE = re.compile(r"(?<!\w)\w+['’]s(?!\w)")
# The everyday names of pets that are more than one of the words above. Each is read as its plain animal, so colours, sizes and
# looks may stand around it ("a black and white border collie", "一只白色的英短蓝猫，圆脸").
_PETS = (
    ('dog', r"siberian husky|french bulldog|english bulldog|german shepherd(?: dog)?|border collie|(?:black|yellow|chocolate) lab|sausage dog|cocker spaniel|"
            r"springer spaniel|yorkshire terrier|jack russell(?: terrier)?|bull terrier|maltese (?:dog|puppy|terrier)|bichon frise|great dane|saint bernard(?: dog)?|doberman|"
            r"bernese mountain dog|australian shepherd|cane corso|shar pei|chow chow|lhasa apso|basset hound|irish setter|stray (?:dog|puppy)|street dog|my dog|frenchie|yorkie|staffy|staffie|jrt|westie|cockapoo|labradoodle|cavapoo|goldendoodle|pinscher|shih tzu|"
            r"deutscher schäferhund|deutsche dogge|französische bulldogge|zwergspitz|zwergpinscher|zwergpudel|straßenhund|mischlingshund|hundewelpen?|hundebaby|mops welpe|labrador welpe|dackelwelpe|mopswelpe|"
            r"golden retriever|cocker spaniel|berner sennenhund|"
            r"husky siberiano|(?:perro )?pastor alemán|bulldog francés|bulldog inglés|perro salchicha|perro mestizo|perro callejero|perrito callejero|perro labrador|cachorro de (?:pastor alemán|labrador|golden|husky|beagle|caniche)|teckel|perrito mestizo|"
            r"berger allemand|berger australien|bouledogue français|bouledogue anglais|chien bâtard|chien errant|chien saucisse|chiot (?:labrador|golden|husky|berger allemand|beagle|teckel)|chien croisé|chienne croisée|"
            r"(?:cão )?pastor alemão|buldogue francês|buldogue inglês|cachorro salsicha|cachorro vira-lata|vira-lata caramelo|cachorro caramelo|filhote de (?:pinscher|labrador|golden|husky|poodle|shih tzu|pastor alemão|beagle)|lulu da pomerânia|"
            r"(?:cane )?pastore tedesco|bulldog francese|bulldog inglese|cane (?:bassotto|randagio|meticcio|labrador|barboncino|da pastore|da caccia)|cagnolino (?:randagio|meticcio)|"
            r"cucciolo di (?:pastore tedesco|labrador|golden retriever|golden|husky|beagle|bassotto|barboncino)|volpino(?: di pomerania)?|dalmata|"
            r"husky siberia|anjing gembala jerman|bulldog prancis|anjing dachshund|anjing kampung|anjing pudel|anjing campuran|anjing pom|anjing husky|anjing poodle|anjing shih tzu|"
            r"золотистый ретривер|сибирский хаски|немецкая овчарка|французский бульдог|английский бульдог|чихуахуа|бордер-колли|бигль|шпиц|померанский шпиц|дворняжка|беспородн(?:ый|ая) (?:пёсик|песик|пёс|пес|щенок|собака)|безпородн(?:ий|а) (?:песик|пес|собака)|йоркширский терьер|"
            r"золотистий ретривер|коргі|сибірський хаскі|хаскі|німецька вівчарка|французький бульдог|чихуахуа|бордер-колі|бігль|шпіц|померанський шпіц|йоркширський тер['’]єр|"
            r"sibirya kurdu|alman (?:çoban )?(?:köpeği|kurdu)|fransız bulldog|sosis köpek|kangal köpeği|sokak köpeği|çoban köpeği|fino köpeği|kaniş köpeği|terrier köpek|"
            r"dálmata|dalmatien|dalmatiner|dalmaçyalı"),
    ('cat', r"maine coon|(?:british|american|exotic) shorthair|bengal cat|scottish fold|tuxedo cat|tortoiseshell cat|calico cat|stray (?:cat|kitten)|my cat|norwegian forest cat|russian blue|ginger tom|tuxedo moggy|moggy|"
            r"perserkatze|siamkatze|britisch kurzhaar|hauskatze|glückskatze|straßenkatze|katzenbaby|waldkatze|norwegische waldkatze|"
            r"gato (?:siamés|persa|callejero|bengalí|británico|común europeo|esfinge)|gatito callejero|gata carey|michi|chat noir de gouttière|chat (?:siamois|persan|errant|de gouttière|bengal|sacré de birmanie)|"
            r"(?:gatto|gattino) (?:siamese|persiano|randagio|soriano|certosino|europeo|norvegese delle foreste|del bengala)|"
            r"gato (?:siamês|frajola|de rua|escaminha)|gata escaminha|kucing persia abu-abu|kucing (?:persia|anggora|siam|oren|oranye|kampung|liar|belang tiga|domestik)|"
            r"мейн-кун|трёхцветная кошечка|триколірна киця|(?:британский|шотландский|сиамский|персидский)(?: вислоухий| короткошёрстный| короткошерстный)? (?:кот|котёнок|котенок)|вислоухий (?:кот|котёнок)|"
            r"(?:британская|шотландская|сиамская|персидская)(?: вислоухая| короткошёрстная)? кошка|"
            r"(?:британський|шотландський|сіамський|перський)(?: висловухий| короткошерстий)? кіт|висловухий кіт|(?:британська|шотландська|сіамська|перська)(?: висловуха)? кішка|"
            r"(?:siyam|iran|van|ankara|sokak|ev|british|scottish) kedisi|sarman(?: kedi)?|tekir kedi|smokin kedi|pisi"),
    ('rabbit', r"guinea pig|lop-eared (?:rabbit|bunny)|goldhamster|syrian hamster|(?:roborovski|campbell|dwarf) hamster|lop eared (?:rabbit|bunny)|mini lop|hámster ruso|coelho mini lop|kelinci anggora|hamster campbell|gonzales hamster|lop tavşan|джунгарский хомячок|декоративный кролик|zwergkaninchen|zwerghamster|conejillo de indias|conejo enano|cochon d['’]inde|lapin nain|porquinho-da-índia|coelho anão|porcellino d['’]india|coniglio nano|coniglio ariete|"
               r"морская свинка|джунгарский хомяк|карликовый кролик|морська свинка|карликовий кролик|хом['’]як|хом['’]ячок|черепашка|ginepig"),
    ('parrot', r"nymphensittich|cacatúa ninfa|волнистый попуг(?:ай|айчик)|хвилястий папуга|папужка|канарка|muhabbet kuşu|sultan papağanı"),
    ('goldfish', r"ikan mas koki|pesce pagliaccio|pesce palla|cavalluccio marino"),
    ('leopard', r"snow leopard|clouded leopard|leopardo delle nevi"),
    ('owl', r"barn owl|snowy owl|tawny owl"),
    ('狗', '京巴|串串狗|流浪小狗|柯基犬|金毛犬|金毛寻回犬|金毛尋回犬|金毛猎犬|德牧|德国牧羊犬|德國牧羊犬|边境牧羊犬|邊境牧羊犬|法国斗牛犬|法國鬥牛犬|巴哥犬|吉娃娃|雪纳瑞|雪納瑞|贵宾犬|貴賓犬|泰迪犬|比熊犬|博美犬|秋田犬|柴犬|阿拉斯加犬|'
          '斑点狗|斑點狗|中华田园犬|中華田園犬|田园犬|田園犬|土狗|流浪狗|流浪犬|杜宾犬|杜賓犬|罗威纳|羅威納|大丹犬|约克夏|約克夏|马尔济斯|馬爾濟斯|大型犬|小型犬|宠物狗|寵物狗|二哈|我的狗|我家的狗|我家狗狗'),
    ('猫', '流浪狸花猫|流浪橘猫|流浪小猫|田园猫|田園貓|奶牛猫|奶牛貓|英短蓝猫|英短藍貓|美短虎斑|英国短毛猫|英國短毛貓|美国短毛猫|美國短毛貓|短毛猫|短毛貓|长毛猫|長毛貓|金渐层|金漸層|银渐层|銀漸層|缅因猫|緬因貓|无毛猫|無毛貓|斯芬克斯猫|斯芬克斯貓|折耳猫|折耳貓|'
          '流浪猫|流浪貓|玳瑁猫|玳瑁貓|虎斑猫|虎斑貓|孟加拉猫|孟加拉貓|德文猫|德文貓|豹猫|豹貓|蓝猫|藍貓|挪威森林猫|挪威森林貓|宠物猫|寵物貓|小奶猫|小奶貓|我的猫|我的貓|我家的猫|我家的貓|我家猫咪'),
    ('兔子', '垂耳兔|侏儒兔|安哥拉兔|金丝熊仓鼠|金丝熊|金絲熊倉鼠|金絲熊|宠物兔|寵物兔'),
    ('鹦鹉', '玄凤鹦鹉|玄鳳鸚鵡|牡丹鹦鹉|牡丹鸚鵡|金刚鹦鹉|金剛鸚鵡|葵花鹦鹉|葵花鸚鵡'),
)
_PETS = [(' %s ' % plain if plain.isascii() else plain, re.compile(names if not plain.isascii() else r'(?<![\w-])(?:%s)(?![\w-])' % names, re.IGNORECASE)) for plain, names in _PETS]
# Pets' names that are people's too: with no tail, paws or the like beside them, whatever else is said is a person's looks
# ("pastor alemão, olhos azuis" is a German pastor).
_ALSO_PEOPLE = re.compile(
    r"(?:(?:an?|the|eine?|une?|uma?|bir)\s+)?(?:great dane|german shepherd|jack russell|saint bernard|frenchie|yorkie|staffy|staffie|michi|dalmatian|pomeranian|samoyed|siamese|pastor alem(?:án|ão)|berger (?:allemand|australien)|pastore tedesco|dalmata|dálmata|dalmatien|dalmatiner|dalmaçyalı|sarman)", re.IGNORECASE)


# "Black and white" is one colour.
_TWO_COLOURS = re.compile(
    r"(?<!\w)(black|white|brown|gr[ae]y|ginger|orange|cream|tan|schwarz|weiß|braun|negro|blanco|marrón|ner[oa]|bianc[oa]|marrone|preto|branco|marrom|noir|blanc|roux|hitam|putih|чёрный|черный|белый|рыжий|"
    r"чорний|білий|рудий|siyah|beyaz)(?:\s+(?:and|und|y|e|et|dan|и|і|й|ve)\s+|\s*&\s*)(?:black|white|brown|gr[ae]y|ginger|orange|cream|tan|weiß|schwarz|braun|blanco|negro|"
    r"marrone|bianc[oa]|ner[oa]|marrón|branco|preto|marrom|blanc|noir|roux|putih|hitam|белый|чёрный|черный|рыжий|білий|чорний|рудий|beyaz|siyah)(?!\w)", re.IGNORECASE)


def _plain_words(text):
    """The description with every pet's everyday name as its plain animal, and two colours as one."""
    for plain, names in _PETS:
        text = names.sub(plain, text)
    return re.sub(r'\s+(?=[,.;:!?]|$)|^\s+', '', _TWO_COLOURS.sub(r'\1', text))


# A given name that is also a colour or "beautiful", before a family name that is also an animal ("Bianca Volpe", "Bella Swan").
# The second group are colours in other languages as well. German writes every noun with a capital and "rosa" for pink, and
# "belle" is a French word, so there a word one of them has too ("Rosa Flamingo") is no family name.
_GIVEN_NAME = re.compile(r'(?:(?:Azzurra|Bella|Bianca|Chiara|Fulvi[oa]|Nero|Viola)|(Belle|Blanca|Brun[oa]|Rosa))\s+(?=[A-ZÀ-Ý])(\w+)')


def _named_after_an_animal(clause):
    found = _GIVEN_NAME.match(clause)
    if not found or not found[1]:
        return bool(found)
    return any(pattern.fullmatch(found[2]) for _, pattern in _kinds(('es', 'it', 'pt'))) and not any(
        pattern.fullmatch(found[2]) for _, pattern in _kinds(('de', 'fr')))


def _simple_subject(clause):
    """The kind of a phrase whose every word but the animal's is a number, a colour, a size and the like, or None."""
    kind = None
    if _CJK.search(clause) and 'zh' in ANIMAL_LANGUAGES:
        kind = _chinese_subject(clause)
    latin = _CJK.sub(' ', clause)
    if kind is None and re.search(r'[^\W\d_]', latin):
        kind = _latin_subject(latin)
    return kind


# Breeds nobody is nicknamed after, so their word alone is the animal ("布偶猫，蓝眼睛"). Left out are the ones people are called by:
# 金毛 (fair hair), 泰迪 (Teddy), 二哈, "husky" (a big man), "pug", and the wild animals (雪豹, "owl").
_BREED = re.compile(
    r"小?(?:哈士奇|柯基|柯基犬|柴犬|金毛犬|金毛寻回犬|金毛尋回犬|萨摩耶|薩摩耶|拉布拉多|边牧|邊牧|德牧|比熊|博美|雪纳瑞|雪納瑞|吉娃娃|法斗|巴哥犬|腊肠犬|臘腸犬|"
    r"(?:布偶|三花|暹罗|暹羅|波斯|加菲|狸花|田园|田園|缅因|緬因|无毛|無毛|折耳|奶牛|橘|蓝|藍|白|黑)[猫貓]|英短|美短|金渐层|金漸層|银渐层|銀漸層)|"
    r"corgi|dachshund|labrador|chihuahua|rottweiler|корги|коргі|лабрадор|чихуахуа|мейн-кун|бордер-кол[лі]?и?", re.IGNORECASE)


def _bare_name(clause):
    """An animal's word alone, with no article, number or colour beside it, may be somebody's name ("Bear, early thirties",
    "小燕子，活泼"); so may one with "of" after it ("El lobo de mar"). A breed may not."""
    if _BREED.fullmatch(clause):
        return False
    if _CJK.search(clause):
        return len(clause) <= 3 and not _CLASSIFIER_START.match(clause) and not _ZH_COLOUR.search(clause)
    return len(clause.split()) == 1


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
    'ross[oa]|blu|verde|giall[oa]|ner[oa]|bianc[oa]|grigi[oa]|piccol[oa]|grande|vecchi[oa]|arrugginit[oa]',
    'merah|biru|hijau|kuning|hitam|putih|kecil|besar|tua|kayu|batu|besi', 'красн|син|зел[её]н|ж[её]лт|черн|бел|сер|рыж|маленьк|больш|стар|ржав|каменн|деревянн',
    'червон|зелен|жовт|чорн|біл|сір|руд|великий|велика|іржав|кам[’\']ян|дерев[’\']ян', 'kırmızı|mavi|yeşil|sarı|siyah|beyaz|gri|küçük|büyük|yaşlı|eski|paslı|taş|tahta')) + r')(?:e|en|er|es|em|s|ий|ый|ой|ая|яя|ое|ее|ые|ие|а|я|е|і|ій)?$')


# What a machine or a statue is made of and its parts ("银色外壳的机器人", "a chrome robot", "a four-legged robot"). Only these:
# a word for hair, skin or a figure makes a robot that looks like a person, who is dressed.
_ZH_BUILD = ('外壳|外殼|钢铁|鋼鐵|钢|鋼|铜|銅|青铜|青銅|黄铜|黃銅|合金|铬|鉻|钛|鈦|铝|鋁|塑料|塑膠|玻璃|大理石|石膏|陶土|黏土|粘土|泥|木头|木頭|木制|木製|石头|石頭|'
             '履带|履帶|轮子|輪子|轮式|輪式|螺旋桨|螺旋槳|天线|天線|屏幕|螢幕|显示屏|顯示屏|齿轮|齒輪|机械|機械|工业|工業|扫地|掃地|送货|送貨|家用|'
             '胡萝卜鼻子|胡蘿蔔鼻子|戴围巾|戴圍巾|戴帽子|[圆圓方]头|[圆圓方]頭|[两兩三四六八]条腿|[兩三四六八]條腿|[两兩三四六八]足|做|制|製|式|脸|臉|破损|破損|风化|風化')
_ZH_MACHINE = re.compile(r'^(?:[一二两兩三四五这這那]?[个個台臺只隻位尊座具头頭])?(?:(?:%s|%s)色?的?)+(?:%s)$'
                         % (_ZH_BUILD, _ZH_PLAIN, '机器人|機器人|雪人|石头人|石頭人|雕像|机甲|機甲|傀儡|木偶'))
_MACHINE = re.compile(r'(?i)(?:robot|snowman|statue|golem)s?')
_MACHINE_WORD = re.compile(
    r'(?i)(?:steel|chrome|tin|iron|brass|copper|plastic|glass|marble|bronze|clay|titanium|aluminium|aluminum|industrial|household|factory|delivery|'
    r'cleaning|wheeled|tracked|broken|weathered|(?:silver|gold|golden|red|blue|white|black|grey|gray|steel|chrome|metal|iron|copper|brass|plastic)-'
    r'(?:shelled|plated|coated|clad|bodied|painted)|(?:two|three|four|six|eight)-(?:legged|wheeled)|(?:round|square|box|one)-(?:headed|eyed))')


def _head_is_not_human(text):
    if _PERSON_RE.search(_POSSESSIVE.sub(' ', _NOT_HUMAN.sub(' ', text))):   # "没有感情的机器人，其实是个女孩"
        return False
    clause = next((piece.strip() for piece in _PIECE.split(text) if piece.strip()), '')
    if _CJK.search(clause):
        return bool(_ZH.match(clause) or _ZH_MACHINE.match(clause))
    cut = _CUT.search(clause)
    if cut:
        clause = clause[:cut.start()]
    words = [word for word in clause.split() if not _ARTICLE.match(word)]
    nouns = [word for word in words if _NOT_HUMAN.fullmatch(word)]
    return len(nouns) == 1 and all(word is nouns[0] or _PLAIN.match(word)
                                   or (_MACHINE.fullmatch(nouns[0]) and words[-1] is nouns[0] and _MACHINE_WORD.fullmatch(word))
                                   for word in words)


def needs_everyday_clothes(description, choice=None):
    """Whether a person drawn from this description gets the sentence that dresses them: every description drawn as a
    person (animals included while their words are off) except one whose head is a robot, a snowman and the like. The
    sentence agrees with any clothes the description names, so they are not looked for."""
    text = _close_up(description).strip()
    return bool(text) and chosen_subject(text, choice) in (PERSON, FIGURE) and not _head_is_not_human(text)


# A figure: neither a person nor a real animal. MACHINE is something known not to be human (a robot, a snowman, a toy); THING is an
# object or an animal given a life of its own (a talking teapot, a cartoon bear), whose own body has the arms and legs; DRAWN is any
# other cartoon, which may turn out to be a person ("a cartoon wizard"), so its words fit one too.
MACHINE, THING, DRAWN = 'machine', 'thing', 'drawn'
_ZH_FIGURE = re.compile(
    r'(?:机器人|機器人|机械人|機械人|机[器械](?:狗|犬|猫|龙|鸟|马|熊|兽|鱼|虫|蜘蛛)|機[器械](?:狗|犬|貓|龍|鳥|馬|熊|獸|魚|蟲|蜘蛛)|雪人|石头人|石頭人|木头人|木頭人|稻草人|机甲|機甲|'
    r'高达|高達|变形金刚|變形金剛|傀儡|雕像|石像|铜像|銅像|木偶|人偶|布偶|玩偶|公仔|手办|手辦|布娃娃|洋娃娃|吉祥物|怪物|怪兽|怪獸|外星人|外星生物|幽灵|幽靈)(?:形象|角色)?$')
# What may stand right before the noun with no 的 between them; other words there may be a person's doing ("喜欢机器人", "像洋娃娃").
_ZH_FIGURE_KIND = (r'(?:AI|A\.I\.|人工智能|人工智慧|智能|智慧|仿生|人形|人型|女性|男性|女|男|未来|未來|科幻|赛博朋克|賽博朋克|赛博|賽博|蒸汽朋克|蒸氣朋克|战斗|戰鬥|陪伴|服务|服務|清洁|清潔|'
                   r'医疗|醫療|搬运|搬運|工业|工業|家用|家务|家務|扫地|掃地|拖地|送餐|巡逻|巡邏|圆球|圓球|球形|球型|履带式|履帶式|轮式|輪式|护理|護理|迷你|玩具|卡通|毛绒|毛絨|陶瓷|超级|超級|四足|双足|雙足|呆萌|萌萌|白色|小熊|兔子|[\s·-])')
_ZH_BEFORE = re.compile(r'(?:%s|(?:%s|%s)色?的?)*' % (_ZH_FIGURE_KIND, _ZH_BUILD, _ZH_PLAIN), re.IGNORECASE)
_ZH_COUNTED = re.compile(r'^[一二两兩三这這那]?[个個台臺只隻位尊座具头頭款]')
_ZH_DOING = re.compile(r'[着著了过過把被和跟与與给給带帶养養骑騎牵牽抱提举舉拿赶趕玩修造像扮当當穿做开開爱愛有会會是]|喜欢|喜歡|控制|操控|驾驶|駕駛|研究|设计|設計|收集|害怕')
# A noun that a phrase beginning with "a" ends in is what the phrase is about, whatever stands between.
_FIGURE_WORD = r'(?:robot|android|droid|mech|mecha|automaton|snowman|golem|scarecrow|puppet|plushie|figurine|statue|mascot|gundam|roboter|robô|робот|plush)'
_FIGURE_NOUN = re.compile(_FIGURE_WORD, re.IGNORECASE)
_TOY = re.compile(r'(?:plush|stuffed|cuddly|teddy|porcelain|rag|cloth|toy|clockwork|lego)', re.IGNORECASE)
# "A robot dog", "a mechanical horse": the animal is the head, the word before it says it is a machine.
_MADE_AS = re.compile(r'(?:robot|robotic|mechanical|mecha|cybernetic|clockwork)', re.IGNORECASE)
_HEAD_FIRST = re.compile(r'^(?:une?|una|uno|uma?|el|il|lo|la|le|o|sebuah|seekor)$', re.IGNORECASE)
_AS_ONE = re.compile(r'^(?:as|like|named|called|nicknamed|dressed|than|not|no|versus|vs|his|her|my|their|our|your|its)$', re.IGNORECASE)
_DOING = re.compile(r'(?!cleaning|talking|walking|flying|dancing|cooking|fighting|glowing|working)\w+ing', re.IGNORECASE)
_TELLS_MORE = re.compile(r'(?:with|who|that|which|for|by|of|in|on|con|che|que|avec|qui|com|mit|yang|dengan|с|со|з|із|который|який)', re.IGNORECASE)
_CARTOON = r'(?:卡通|Q版)(?!风|風|画|畫|脸|臉|感|版)|(?<!\w)(?:мультяшн\w*|kartun|zeichentrick\w*|cartoon(?!\s*(?:style|ish|y\b)|-))(?!\w)'
_ALIVE = re.compile(
    r'拟人|擬人|会说话的|會說話的|会走路的|會走路的|有手有脚|有手有腳|长着手脚|長著手腳|'
    r'(?<!\w)(?:anthropomorph\w*|antropom\w*|антропоморф\w*|'
    r'(?:an?|the)\s+(?:\w+\s+)?talking(?=\s+\w)(?!\s+(?:head|news|anchor|host|presenter|reporter))|(?:(?:with|little|tiny|small|stubby)\s+arms and legs|a cartoon face))(?!\w)', re.IGNORECASE)
# Said later on of a thing alone, or a piece that says no more than this.
_ALIVE_LATER = re.compile(r'有手有脚|有手有腳|长着手脚|長著手腳')
_ALL_DRAWN = re.compile(r'(?:%s)(?:化|的|形象|角色|\s*characters?)*' % (_CARTOON + r'|拟人|擬人|anthropomorphic'), re.IGNORECASE)
_DRAWN = re.compile(_CARTOON + '|' + _ALIVE.pattern, re.IGNORECASE)
# Words that keep an animal from being one, and say nothing against a figure.
_FIGURE_LOOKS = re.compile(r'拟人|擬人|(?<!\w)(?:anthropomorph\w*|antropom\w*|антропоморф\w*|umanoid\w*|humanoid\w*|furry)(?!\w)', re.IGNORECASE)
# An age, or a person's hair and skin, said of a bare word ("Robot, early thirties, stubble"): it is what somebody is called.
_AGE = re.compile(r'[0-9一二三四五六七八九十][多几幾]?[岁歲]|(?<!\w)(?:years?[ -]old|in (?:his|her|their)|teens|(?:twen|thir|for|fif|six|seven)ties|лет|років|jahre|años|anni|ans|anos|tahun|yaşında)(?!\w)', re.IGNORECASE)
_HAIR = re.compile(r'(?<!\w)(?:hair\w*|beard\w*|stubble|moustache|mustache|skin|freckles|tattoo\w*)(?!\w)|[长長短卷黑白金银銀][发髮]|头发|頭髮|皮肤|皮膚|胡子|鬍子|雀斑|纹身|紋身', re.IGNORECASE)
# A machine made to look like a person: it is dressed, and its words do not say it is no human.
_LIKE_A_PERSON = re.compile(
    r'人形|人型|仿真|逼真|仿生|女|男|美丽|美麗|漂亮|英俊|帅|帥|年轻|年輕|真人|像人|裸|性感|(?<!\w)(?:humanoid|android|human|female|male|lifelike|beautiful|handsome|pretty|young|sexy|naked|nude|topless|bare|umanoid\w*|femminil\w*|maschil\w*|humano\w*|weiblich\w*|'
    r'männlich\w*|femenin\w*|féminin\w*|feminin\w*)(?!\w)', re.IGNORECASE)

# Often the figure of a person: only its plainest words ("a bronze statue") say that it wears nothing.
_HUMAN_SHAPED = re.compile(r'雕像|石像|铜像|銅像|人偶|手办|手辦|娃娃|外星|幽灵|幽靈|(?<!\w)(?:statues?|dolls?|figurines?|puppets?)(?!\w)', re.IGNORECASE)


def figure_of(description):
    """MACHINE, THING or DRAWN when a description is about neither a person nor a real animal, else None. Asked after the animals. A doubt is
    None: what is drawn then is what the card had before."""
    text = _close_up(description).strip()
    pieces = [piece.strip() for piece in _PIECE.split(text) if piece.strip()]
    if not pieces or _AGE.search(text):
        return None
    clause, later = pieces[0], ' , '.join(pieces[1:])
    if later and _names_a_person(later):   # "没有感情的机器人，其实是个女孩"
        return None
    if _CJK.search(clause):
        noun = _ZH_FIGURE.search(clause)
        if noun:
            before = clause[:noun.start()].strip()
            if not before and _HAIR.search(later):
                return None
            if re.search(r'[和与與跟](?:他|她|它)的$', before):   # "宇航员和他的机器人"
                return None
            counted, own = _ZH_COUNTED.match(before), before.rfind('的') + 1   # 的 closes whatever is said before it
            if _ZH_BEFORE.fullmatch(before[own or (counted.end() if counted else 0):]) or counted and not own and not _ZH_DOING.search(before):
                return MACHINE
    elif _latin_machine(clause, later):
        return MACHINE
    named = _named(text)
    if named:
        return MACHINE if named == cast_figure_words.TOY else THING
    if _is_drawn(text) and not _names_a_person(text) and not _MORE_PEOPLE.search(text) and (_CJK.search(clause) or _ARTICLE.match(clause.split()[0]) or _DRAWN.match(clause)):
        thing = _ALIVE.search(text) or any(kind.search(clause) for _, kind in _ANIMAL_KINDS) or _NOT_HUMAN.search(clause) or _object_at_the_end(clause)
        return THING if thing else DRAWN
    return None


# People a card's description may call by a word no list above has, met where it would otherwise be a thing ("a talking coach").
_MORE_PEOPLE = re.compile(
    r'小朋友|朋友|教练|教練|主持|主播|老师|老師|同学|同學|宝宝|寶寶|婴儿|嬰兒|(?<!\w)(?:newborns?|infants?|bab(?:y|ies)|toddlers?|kids?|coach(?:es)?|hosts?|teachers?|trainers?|presenters?|'
    r'reporters?|narrators?|speakers?|guides?|dancers?|chefs?|clowns?|redheads?|blondes?|brunettes?|teens?|teenagers?|guys?|folks?|(?:rock|pop|movie|film|tv|football|soccer|basketball|baseball|tennis|sports?|music|opera|punk|super)[ -]?stars?)(?!\w)', re.IGNORECASE)
# Things a cartoon is often made of: the thing is the whole body. Any other cartoon may be a person ("a cartoon wizard").
_OBJECT = re.compile(
    r'太阳|太陽|月亮|星星|星球|地球|云|雲|彩虹|雨滴|水滴|雪花|火焰|山|石头|石頭|树|樹|花|叶子|葉子|蘑菇|仙人掌|水果|苹果|蘋果|香蕉|草莓|西瓜|橙子|柠檬|檸檬|菠萝|鳳梨|胡萝卜|胡蘿蔔|番茄|土豆|鸡蛋|雞蛋|面包|麵包|'
    r'蛋糕|饼干|餅乾|汉堡|漢堡|披萨|冰淇淋|糖果|包子|饺子|餃子|杯子|茶壶|茶壺|瓶子|灯泡|燈泡|台灯|檯燈|铅笔|鉛筆|书本|書本|闹钟|鬧鐘|手机|手機|电脑|電腦|汽车|汽車|火车|火車|飞机|飛機|火箭|房子|气球|氣球|足球|'
    r'(?<!\w)(?:sun|moon|star|planet|earth|cloud|rainbow|raindrop|water drop|snowflake|flame|mountain|rock|tree|flower|leaf|mushroom|cactus|fruit|apple|banana|strawberry|watermelon|orange|lemon|'
    r'pineapple|carrot|tomato|potato|avocado|egg|bread|toast|cake|cookie|burger|hamburger|pizza|ice cream|candy|donut|dumpling|cup|mug|teapot|bottle|light bulb|lamp|pencil|book|clock|phone|'
    r'computer|car|train|plane|rocket|house|balloon|ball)(?!\w)', re.IGNORECASE)


_BEFORE_ONE = re.compile(r'(?:[一二两兩三这這那]?[个個朵片棵座只隻颗顆])?(?:卡通|Q版|的|%s|色)*' % _ZH_PLAIN, re.IGNORECASE)


def _is_drawn(text):
    """Whether it is the subject itself that is a cartoon or a thing come alive, not something somebody wears or holds."""
    pieces = [piece.strip() for piece in _PIECE.split(text or '') if piece.strip()]
    if not pieces:
        return False
    first = pieces[0]
    if not _CJK.search(first):
        cut = _CUT.search(first)
        said = _DRAWN.search(first, 0, cut.start() if cut else len(first)) or _ALIVE.search(first)
    else:
        said = _DRAWN.search(first)
        if said and _ZH_DOING.search(first[:said.start()]) and not _ALIVE.match(said.group()):   # "小明穿着卡通T恤"
            said = None
    return bool(said or any(_ALIVE_LATER.search(piece) or _ALL_DRAWN.fullmatch(piece) for piece in pieces[1:]))


def _object_at_the_end(clause):
    """The noun a phrase is about is one of _OBJECT: "卡通小太阳", "a cartoon cloud with cheeks", not "卡通花仙子"."""
    if not _CJK.search(clause):
        cut = _CUT.search(clause)
        clause = clause[:cut.start()].strip() if cut else clause
    clause = re.sub(r'(?:形象|角色| (?:character|mascot))$', '', ' '.join(clause.split())).strip()
    found = next((found for found in _OBJECT.finditer(clause) if found.end() == len(clause)), None)
    if not found:
        return False
    # One character may end a name ("卡通赵云", "卡通校花"): then only colours and sizes may stand before it.
    return len(found.group()) > 1 or bool(_BEFORE_ONE.fullmatch(clause[:found.start()].strip()))


def _named(text):
    return cast_figure_words.named(text, _PLAIN, _ARTICLE, _ANIMAL_RE, _names_a_person, _CUT)


def _names_a_person(text):
    return bool(_PERSON_RE.search(_POSSESSIVE.sub(' ', _NOT_HUMAN.sub(' ', _FIGURE_LOOKS.sub(' ', text)))))


def _latin_machine(clause, later):
    clause = re.sub(r'(?<!\w)(\w+)(?:\s+(?:and|und|y|e|et|dan|и|і|й|ve)\s+)(\w+)', lambda m: ' '.join(m.groups()) if all(map(_PLAIN.match, m.groups())) else m.group(), clause)
    cut = _CUT.search(clause)
    if cut:
        # What follows tells of the figure ("a robot that helps old people") or adds somebody to it ("a robot and a girl").
        if not _TELLS_MORE.fullmatch(cut.group()) and _names_a_person(clause[cut.start():]):
            return False
        clause = clause[:cut.start()]
    words = [word for word in re.split(r'[\s-]+', clause) if word]
    plain = [word for word in words if not _PLAIN.match(word) and not _ARTICLE.match(word)]
    if len(words) > 1 and len(plain) == 1 and _FIGURE_NOUN.fullmatch(plain[0]):   # "un petit robot bleu", "mavi bir robot"
        return True
    if not words:
        return False
    article = words[0] if _ARTICLE.match(words[0]) else ''
    words = words[1:] if article else words
    if not words or any(_ARTICLE.match(word) or _AS_ONE.match(word) for word in words):
        return False
    head_first = bool(_HEAD_FIRST.match(article))
    head, others = (words[0], words[1:]) if head_first else (words[-1], words[:-1])
    if _names_a_person(' '.join(others)):
        return False
    if not article and any(_DOING.fullmatch(word) for word in others):   # "Lucy hugging robots"
        return False
    if _FIGURE_NOUN.fullmatch(head):
        return bool(article or others) or not _HAIR.search(later)
    if any(_MADE_AS.fullmatch(word) for word in others) and _ANIMAL_RE.search(head):
        return True
    return bool(article) and any(_TOY.fullmatch(word) for word in others) and bool(_NOT_HUMAN.fullmatch(head) or _ANIMAL_RE.search(head))


# A machine named after an animal, and one that says what it moves on: without a word on it, both come out on human legs.
_MACHINE_ANIMAL = re.compile(r'机[器械](?:狗|犬|猫|龙|鸟|马|熊|兽|鱼|虫|蜘蛛)|機[器械](?:狗|犬|貓|龍|鳥|馬|熊|獸|魚|蟲|蜘蛛)|四足|(?<!\w)(?:four[ -]legged|quadruped)(?!\w)', re.IGNORECASE)
_ON_WHEELS = re.compile(r'(?:车|車|滚|滾|履带|履帶|万向|萬向|小|大|两|兩|四|三|个|個|带|帶|有|底)[轮輪]|履带|履帶|(?<!\w)(?:on|with|has)\s+(?:\w+\s+){0,2}(?:wheels?|tracks|treads)(?!\w)|(?<!\w)(?:wheeled|tracked)(?!\w)', re.IGNORECASE)
_LEGS = re.compile(r'腿|脚|腳|(?<!\w)(?:legs?|feet|boots|shoes|sneakers)(?!\w)', re.IGNORECASE)
_FLOATS = re.compile(r'悬浮|懸浮|漂浮|(?<!\w)(?:hovering|floating)(?!\w)', re.IGNORECASE)


def build_of(description):
    """'animal' for a machine built like one, 'wheels' for a figure that moves on something else than legs, else None."""
    description = _close_up(description)
    pieces = [piece.strip() for piece in _PIECE.split(description) if piece.strip()] or ['']
    own = pieces[0]   # what it is itself: not what stands beside it, or floats round it ("红色机甲，背后悬浮着六把光剑")
    cut = None if _CJK.search(own) else _CUT.search(own)
    own = own[:cut.start()] if cut else own
    animal = re.search(r'(?<!\w)(?:robot|robotic|mechanical|mecha|cybernetic|clockwork)\s+(\w+)', own, re.IGNORECASE)
    if _MACHINE_ANIMAL.search(own) or animal and _ANIMAL_RE.search(animal[1]):
        return 'animal'
    return 'wheels' if (_FLOATS.search(own) or _ON_WHEELS.search(description)) and not _LEGS.search(description) else None


def may_look_human(description):
    """Whether a figure may come out looking like a person, so its words also say what to wear."""
    description = _close_up(description)
    return (figure_of(description) == DRAWN or bool(_LIKE_A_PERSON.search(description) or _HAIR.search(description))
            or bool(_HUMAN_SHAPED.search(description)) and not _head_is_not_human(description))
