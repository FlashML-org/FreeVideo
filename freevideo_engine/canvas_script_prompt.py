"""Text the script breakdown writes for the video model, not for the page: the description of a shot that only has
someone speaking, one whole sentence for each case in English and Chinese. A shot's description takes the side of the
script's own language (canvas_script._speaking), so these never show in another language and are not interface text:
scripts/i18n_extract.py leaves this file out, as it leaves out the other model prompts (prompt_vlm/, dubbing/).
"""

# What a shot that only has someone speaking shows, one whole sentence for each case, in English and Chinese; the shot's
# description takes the side of the script's own language (it goes to the video model with the script's words).
SPEAKING_TWO = ('{first} and {second} talk', '{first}和{second}对话')
SPEAKING_VOICE = ('A voice is heard', '画外传来说话声')
SPEAKING = ('{who} speaks', '{who}说话')
SPEAKING_HOW = ('{who} speaks, {how}', '{who}{how}说话')
SPEAKING_TO = ('{who} speaks to {toward}', '{who}对{toward}说话')
SPEAKING_TO_HOW = ('{who} speaks to {toward}, {how}', '{who}{how}对{toward}说话')
# A longer manner ("头也不抬") reads as its own clause before whom the line is said to.
SPEAKING_TO_AFTER = ('{who}, {how}, speaks to {toward}', '{who}{how}，对{toward}说话')
