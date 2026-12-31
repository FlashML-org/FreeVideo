"""The dubbing page's own voice, written as a plugin, and a canvas card that reads a text aloud in the voice of a recording.

The voice is the pattern a dubbing backend plugin copies: register(api) names the backend and where its class lives
("module:Class", importable by the dubbing worker, which is a process of its own). Everything else (model folder, loading,
speed, closing) is the backend class's, as for any backend. The card's work is freevideo_engine/dubbing/speech.py."""

CARD = dict(en='Read aloud', zh='朗读', de='Vorlesen', es='Leer en voz alta', fr='Lire à voix haute', id='Bacakan', ru='Чтение вслух', tr='Sesli oku', uk='Читання вголос',
            it='Leggi ad alta voce', pl='Czytaj na głos',
            **{'pt-BR': 'Ler em voz alta', 'zh-Hant': '朗讀'})
DOING = dict(en='Reading aloud', zh='正在朗读', de='Wird vorgelesen', es='Leyendo en voz alta', fr='Lecture en cours', id='Sedang membacakan', ru='Идет чтение', tr='Sesli okunuyor', uk='Триває читання',
             it='Lettura ad alta voce', pl='Czytanie na głos',
             **{'pt-BR': 'Lendo em voz alta', 'zh-Hant': '正在朗讀'})
VOICE = dict(en='Voice', zh='声音', de='Stimme', es='Voz', fr='Voix', id='Suara', ru='Голос', tr='Ses', uk='Голос',
             it='Voce', pl='Głos', **{'pt-BR': 'Voz', 'zh-Hant': '聲音'})
TEXT = dict(en='Text', zh='台词', de='Text', es='Texto', fr='Texte', id='Teks', ru='Текст', tr='Metin', uk='Текст',
            it='Testo', pl='Tekst', **{'pt-BR': 'Texto', 'zh-Hant': '台詞'})
TONE = dict(en='Tone', zh='语气', de='Tonfall', es='Tono', fr='Ton', id='Nada', ru='Тон', tr='Ton', uk='Тон',
            it='Tono', pl='Ton', **{'pt-BR': 'Tom', 'zh-Hant': '語氣'})
SPEED = dict(en='Speed', zh='语速', de='Tempo', es='Velocidad', fr='Vitesse', id='Kecepatan', ru='Скорость', tr='Hız', uk='Швидкість',
             it='Velocità', pl='Tempo', **{'pt-BR': 'Velocidade', 'zh-Hant': '語速'})
SPEECH = dict(en='Speech', zh='声音', de='Sprachausgabe', es='Voz leída', fr='Voix générée', id='Ucapan', ru='Речь', tr='Konuşma', uk='Мовлення',
              it='Voce', pl='Mowa',
             **{'pt-BR': 'Fala', 'zh-Hant': '聲音'})
WHAT = dict(en='What to read', zh='写下要朗读的文字', de='Was vorgelesen wird', es='Qué leer', fr='Texte à lire', id='Teks yang dibacakan', ru='Что прочитать',
            tr='Okunacak metin', uk='Що прочитати',
            it='Testo da leggere', pl='Tekst do przeczytania', **{'pt-BR': 'O que ler', 'zh-Hant': '寫下要朗讀的文字'})
HOW = dict(en='For example: softly, slowly', zh='例如：轻声、慢一点', de='Zum Beispiel: leise, langsam', es='Por ejemplo: suave, lento', fr='Par exemple : doux, lent',
           id='Misalnya: lembut, pelan', ru='Например: тихо, медленно', tr='Örneğin: yumuşak, yavaş', uk='Наприклад: тихо, повільно',
           it='Ad esempio: a bassa voce, lentamente', pl='Na przykład: cicho, powoli',
           **{'pt-BR': 'Por exemplo: suave, lento', 'zh-Hant': '例如：輕聲、慢一點'})
SLOW = dict(en='Slow', zh='慢', de='Langsam', es='Lento', fr='Lent', id='Pelan', ru='Медленно', tr='Yavaş', uk='Повільно',
            it='Lento', pl='Wolno', **{'pt-BR': 'Devagar', 'zh-Hant': '慢'})
FAST = dict(en='Fast', zh='快', de='Schnell', es='Rápido', fr='Rapide', id='Cepat', ru='Быстро', tr='Hızlı', uk='Швидко',
            it='Veloce', pl='Szybko', **{'pt-BR': 'Rápido', 'zh-Hant': '快'})
KANA = dict(en='Write Japanese in kana; kanji may be misread.', zh='日语请用假名书写，汉字可能读错。', de='Schreiben Sie Japanisch in Kana; Kanji werden manchmal falsch gelesen.',
            es='Escriba el japonés en kana; los kanji pueden leerse mal.', fr='Écrivez le japonais en kana ; les kanji peuvent être mal lus.',
            id='Tulis bahasa Jepang dalam kana; kanji bisa salah dibaca.', ru='Пишите по-японски каной: кандзи могут быть прочитаны неверно.',
            tr='Japoncayı kana ile yazın; kanji yanlış okunabilir.', uk='Пишіть японською каною: кандзі можуть бути прочитані неправильно.',
            it='Scrivere il giapponese in kana; i kanji potrebbero essere letti male.',
            pl='Tekst japoński zapisuj w kanie; znaki kanji mogą zostać źle odczytane.',
            **{'pt-BR': 'Escreva o japonês em kana; os kanji podem ser lidos errado.', 'zh-Hant': '日語請用假名書寫，漢字可能讀錯。'})
SHORT = dict(en='This recording is only {n} s long. Choose one that is at least 1 second.', zh='这段录音只有 {n} 秒，请换一段 1 秒以上的。', de='Diese Aufnahme ist nur {n} s lang. Nehmen Sie eine ab 1 s.',
             es='Esta grabación dura solo {n} s. Use una de 1 s o más.', fr='Cet enregistrement ne dure que {n} s. Utilisez-en un d’au moins 1 s.',
             id='Rekaman ini hanya {n} detik. Gunakan yang 1 detik atau lebih.', ru='Эта запись длится всего {n} с. Возьмите запись от 1 с.',
             tr='Bu kayıt yalnızca {n} sn. 1 sn veya daha uzun bir kayıt kullanın.', uk='Цей запис триває лише {n} с. Візьміть запис від 1 с.',
             it='Questa registrazione dura solo {n} s. Sceglierne una di almeno 1 secondo.',
             pl='To nagranie trwa tylko {n} s. Wybierz takie, które trwa co najmniej 1 sekundę.',
             **{'pt-BR': 'Esta gravação tem só {n} s. Use uma de 1 s ou mais.', 'zh-Hant': '這段錄音只有 {n} 秒，請換一段 1 秒以上的。'})
LITTLE = dict(en='Only {n} s of this recording is speech. Choose one with at least 1 second.', zh='这段录音里的人声只有 {n} 秒，请换一段人声在 1 秒以上的。',
              de='In dieser Aufnahme wird nur {n} s gesprochen. Nehmen Sie eine mit mindestens 1 s.', es='En esta grabación solo hay {n} s de voz. Use una con 1 s o más.',
              fr='Cet enregistrement ne contient que {n} s de voix. Utilisez-en un avec au moins 1 s.', id='Suara orang dalam rekaman ini hanya {n} detik. Gunakan yang 1 detik atau lebih.',
              ru='В этой записи всего {n} с речи. Возьмите запись, где речи от 1 с.', tr='Bu kayıtta yalnızca {n} sn konuşma var. En az 1 sn konuşma olan bir kayıt kullanın.',
              uk='У цьому записі лише {n} с мовлення. Візьміть запис, де мовлення від 1 с.',
              it='In questa registrazione ci sono solo {n} s di parlato. Sceglierne una con almeno 1 secondo.',
              pl='Mowa zajmuje w tym nagraniu tylko {n} s. Wybierz nagranie z co najmniej 1 sekundą mowy.',
              **{'pt-BR': 'Só há {n} s de voz nesta gravação. Use uma com 1 s ou mais.', 'zh-Hant': '這段錄音裡的人聲只有 {n} 秒，請換一段人聲在 1 秒以上的。'})
SILENT = dict(en='There is no voice in this recording. Use another one.', zh='这段录音里没有人声，请换一段。', de='In dieser Aufnahme ist keine Stimme. Nehmen Sie eine andere.',
              es='No hay ninguna voz en esta grabación. Use otra.', fr='Il n’y a pas de voix dans cet enregistrement. Utilisez-en un autre.',
              id='Tidak ada suara orang dalam rekaman ini. Gunakan yang lain.', ru='В этой записи нет голоса. Возьмите другую.', tr='Bu kayıtta insan sesi yok. Başka bir kayıt kullanın.',
              uk='У цьому записі немає голосу. Візьміть інший.',
              it="In questa registrazione non c'è alcuna voce. Usarne un'altra.",
              pl='W tym nagraniu nie ma głosu. Użyj innego.', **{'pt-BR': 'Não há voz nesta gravação. Use outra.', 'zh-Hant': '這段錄音裡沒有人聲，請換一段。'})
EMPTY = dict(en='There is no text to read.', zh='还没有写要朗读的文字。', de='Es gibt noch keinen Text zum Vorlesen.', es='No hay ningún texto que leer.', fr='Il n’y a pas de texte à lire.',
             id='Belum ada teks untuk dibacakan.', ru='Нет текста для чтения.', tr='Okunacak metin yok.', uk='Немає тексту для читання.',
             it="Non c'è testo da leggere.", pl='Nie ma tekstu do przeczytania.',
             **{'pt-BR': 'Não há texto para ler.', 'zh-Hant': '還沒有寫要朗讀的文字。'})


def read_aloud(values, context):
    from freevideo_engine.dubbing import speech
    if not speech.sentences(values['text']):
        raise context.refuse(EMPTY, at='text')
    try:
        made = speech.read_aloud(values['text'], values['voice'], context.out, tone=values['tone'].strip(), speed=values['speed'], progress=context.progress)
    except speech.TooShort as short:
        # Rounded down: a length under 1 s is never said to be 1.0.
        n = '%.1f' % max(.1, int(short.seconds * 10) / 10)
        raise context.refuse({language: text.format(n=n if language in ('en', 'zh', 'zh-Hant') else n.replace('.', ','))
                              for language, text in (LITTLE if short.voice else SHORT).items()}, at='voice') from None
    except speech.NoVoice:
        raise context.refuse(SILENT, at='voice') from None
    return dict(speech=made)


HINT = dict(en='Speaks your lines in a recorded voice, in nine languages', zh='用录音里的声音念出台词，支持九种语言',
            de='Spricht Ihren Text mit einer aufgenommenen Stimme, in neun Sprachen', es='Lee sus frases con una voz grabada, en nueve idiomas',
            fr='Dit vos répliques avec une voix enregistrée, dans neuf langues', id='Membacakan dialog dengan suara rekaman, dalam sembilan bahasa',
            ru='Озвучивает реплики голосом из записи, на девяти языках', tr='Repliklerinizi kayıttaki sesle okur, dokuz dilde',
            uk='Озвучує репліки голосом із запису, дев’ятьма мовами', it='Legge le battute con una voce registrata, in nove lingue',
            pl='Czyta kwestie nagranym głosem, w dziewięciu językach', **{'pt-BR': 'Lê suas falas com uma voz gravada, em nove idiomas', 'zh-Hant': '用錄音裡的聲音念出台詞，支援九種語言'})


def register(api):
    api.dubbing_backend('cosyvoice3', 'freevideo_engine.dubbing.backends:CosyVoice3Backend')
    api.node('read_aloud', label=CARD, category='sound', hint=HINT, run=read_aloud, gpu=True, doing=DOING,
             inputs=[dict(name='voice', type='audio', label=VOICE),
                     dict(name='text', type='text', label=TEXT, main=True, placeholder=WHAT, lines=4, hints=dict(kanji_in_japanese=KANA)),
                     dict(name='tone', type='text', default='', label=TONE, main=True, placeholder=HOW),
                     dict(name='speed', type='number', default=1, min=.5, max=2, step=.05, label=SPEED, ends=[SLOW, FAST], main=False)],
             outputs=[dict(name='speech', type='audio', label=SPEECH, main=True)])
