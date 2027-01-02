import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// What makes videos on this computer, as pieces one can change: the pyramid is what is on, the wardrobe at the top right what may
// be put on in the chosen kind. Every rule comes from the engine (backend `accel`, launcher_accel.py): this page shows its rows
// and says its codes in words. A piece or a model is never named here.
Item {
    id: page
    objectName: "accelPane"; visible: false     // until the window opens it (Main.qml)
    readonly property var view: accel.view
    readonly property bool ready: view.ready === true
    readonly property bool known: ready && view.known === true     // this computer has been looked at, now or an earlier time
    readonly property bool reading: ready && view.checking === "reading"
    readonly property bool unread: ready && view.checking === "failed"
    // Whether the page could be used at once was decided long ago for most: only a wait one notices is mentioned.
    property bool slow: false
    readonly property bool lookedOn: visible && reading
    onLookedOnChanged: slow = false             // not when the timer stops: it stops as it rings
    Timer { interval: 2000; running: page.lookedOn; onTriggered: page.slow = true }
    property bool idle: false                   // nothing else is going on in the launcher
    Timer { interval: 6000; running: page.idle && !page.visible; onTriggered: accel.prepare() }
    readonly property bool small: width < 800           // a window under 1000
    // The smallest ones: beside the wardrobe there is no room for three names of levels, nor for lines to the blocks.
    readonly property int cupboard: small ? 250 : 352
    readonly property real side: width - (width < 800 ? 250 : 352) - 60     // from the width alone: a window that changes its size is not taken for narrow on the way
    readonly property bool narrow: small && side > 0 && side < 330
    property bool installed: true               // false: there is no FreeVideo to change yet
    readonly property bool making: ready && view.making === true
    property bool calm: false
    signal installAsked()
    signal foldersAsked()
    signal makersAsked(string name)             // the window of the licences, at the maker with this name

    // ---- the kinds, in the order they are drawn --------------------------------------------------------------
    readonly property var kindWords: ({model: t("Model", "模型"), precision: t("Precision", "精度"), attention_global: t("Attention", "注意力"),
                                       sampler: t("Steps", "步数"), step_cache: t("Cache", "缓存")})
    readonly property var kindOrder: ["model", "precision", "attention_global", "sampler", "step_cache"]
    readonly property var kinds: (ready ? view.groups : []).map(function(group) { return Object.assign({id: group.slots[0]}, group) })
        .filter(function(group) { return kindWords[group.id] !== undefined })
        .sort(function(a, b) { return kindOrder.indexOf(a.id) - kindOrder.indexOf(b.id) })
    readonly property var tabKinds: kinds.length ? kindOrder.filter(function(id) { return kindOf(id) !== null }).map(function(id) { return {id: id} }) : []        // what has nothing that goes with this set is not drawn
    readonly property bool another: !!view.family && view.family !== "h3"
    // The one way of sampling of another video model: nothing is to be told apart, so its steps go without a name. By the row, not by
    // the model alone: a change is drawn before the other model's lists are here.
    readonly property string unnamed: another && view.lists && (view.lists.sampler || []).length === 1 ? view.lists.sampler[0].id : ""
    onKindsChanged: if (kinds.length && !kindOf(tab)) choose("sampler")
    function kindOf(slot) { for (var i = 0; i < kinds.length; i++) if (kinds[i].slots.indexOf(slot) >= 0) return kinds[i]; return null }
    property string tab: "attention_global"
    property string at: ""
    readonly property var kind: kindOf(tab)

    // ---- the layers ------------------------------------------------------------------------------------------
    readonly property var layers: {
        if (!ready) return []
        return dressed(view.layers)
    }
    function dressed(stack) {
        var seen = {}, rows = stack.map(function(row) {
            seen[row.id] = (seen[row.id] || 0) + 1
            var kind = kindOf(row.slots[0])
            return Object.assign({key: row.id + (seen[row.id] > 1 ? "#" + seen[row.id] : ""), spot: row.slots[0] + (seen[" " + row.slots[0]] = (seen[" " + row.slots[0]] || 0) + 1), kind: kind ? kind.id : "", title: page.small || !roomy(titleOf(row)) && row.name !== "Original" ? shortOf(row) : titleOf(row), note: placeOf(row) || (kind && kind.id === "sampler" ? samplerName : ""), busy: busyOf(row), lost: isLost(row.id) || goneWord(row.id) !== "", lack: goneWord(row.id)}, row)
        })
        function rank(row) { var i = kindOrder.indexOf(row.kind); return i < 0 ? kindOrder.length : i }
        rows.sort(function(a, b) { return rank(a) - rank(b) })
        return rows
    }
    // What was just clicked: its row is lit at once and the pyramid says it at once, as the row knows it, before anything is worked
    // out. That stays until the page has done it, however long the rest takes; another answer than that, or none: as it was.
    property string wished: ""
    property int wishedAct: 0
    property var next: null                // undo, redo, restoring and another level: what the page said beforehand it would be
    property string touched: ""           // the level that a press changed which the page has not answered yet
    function wish(id) { next = null; touched = litLevel; wished = id; wishedAct = accel.asked() + 1; unmet.restart() }
    // Pressed again before the page has the last one: what it said was for the state before that, but for a level nothing touched.
    function expect(goes, other) {
        var known = ready && view.goes && (!(view.acts < accel.asked()) || other && other !== touched)
        if (!other) touched = litLevel
        var there = known && goes ? dressed(goes.map(function(row) { return Object.assign({notes: [], bytes: 0}, row) })).filter(function(row) { return row.kind === tab })[0] : null
        // What was said of one level, or of the five, stays while another is looked at; only its Undo is that level's.
        if (!(other && toast.alone && toast.visible && view.alone)) toast.hush()
        else if (!view.alone.done) toast.tell(sayAlone(view.alone), othersToo(view.alone), false, sayAlone(view.alone, "", true))
        next = known && goes && goes.length ? goes : null; wished = there && layerOf(there.id) === null ? there.id : ""; wishedAct = accel.asked() + 1
        if (next) unmet.restart()
    }
    function undo() { expect(ready && view.goes ? view.goes.undo : null); accel.undo() }
    function redo() { expect(ready && view.goes ? view.goes.redo : null); accel.redo() }
    function restoreLevel() { expect(ready && view.goes ? view.goes.restore : null); accel.restoreLevel(levelId) }
    function unwish() { wished = ""; next = null; unmet.stop(); stage.letGo = false; stage.sync() }
    Timer { id: unmet; interval: 30000; onTriggered: page.unwish() }
    readonly property var foretold: {
        var found = wished && lists[tab] ? lists[tab].filter(function(row) { return row.id === wished })[0] : null
        var goes = next || (found && spot === "" ? found.goes : null)
        if (!goes || !goes.length || !ready) return null
        return dressed(goes.map(function(row) {
            var now = view.layers.filter(function(one) { return one.id === row.id })[0]
            return Object.assign({notes: [], bytes: 0, idle: false}, now || {}, row)
        }))
    }
    readonly property var tower: foretold || layers
    // The names the pieces of the lists would have on the pyramid, in its short form.
    readonly property var titles: { var all = []; for (var kind in lists) lists[kind].forEach(function(row) { if (!row.own) all.push(called(row.name) + (kind !== "sampler" ? "" : row.steps > 12 ? " " + row.steps : " 8 + 3")) }); return all }
    readonly property var chosen: { for (var i = 0; i < layers.length; i++) if (layers[i].key === at) return layers[i]; return null }
    function isLost(id) { return ready && !!view.lost && view.lost.indexOf(id) >= 0 }      // a file of this computer that is not there any more
    // Of a piece that a plugin brings: what the plugin is called, and that it is off or was removed; "" for one of ours.
    function pluginOf(id) { var said = ready && view.plugins ? view.plugins[id] : undefined; return said ? (saidIn(said.i18n, true) || {}).name || said.name : "" }
    function goneWord(id) { var said = ready && view.plugins ? view.plugins[id] : undefined; return !said || !said.gone ? "" : said.gone === "off" ? t("Plugin is off", "插件已关闭") : said.gone === "stopped" ? t("Plugin cannot be used now", "插件现在不能使用") : t("Plugin uninstalled", "插件已卸载") }
    function layerOf(id) { for (var i = 0; i < layers.length; i++) if (layers[i].id === id) return layers[i]; return null }
    onLayersChanged: {
        var got = wished ? layerOf(wished) : null
        if (got) { wished = ""; if (!next) unmet.stop(); if (got.kind === tab) { at = got.key; return } }
        if (!chosen || chosen.kind !== tab) choose(tab)
    }
    readonly property string open: kind ? kind.id : ""      // `kind` itself is made anew with every view
    onOpenChanged: fetch()
    onTabChanged: if (!chosen || chosen.kind !== tab) choose(tab)      // the lit layer is always one of the open kind
    // Attention is worked out in two places. Which of them the next piece is for is said first, and changes nothing by itself.
    property string place: ""           // "": both
    readonly property var places: kind && kind.id === "attention_global" && kind.slots.length > 1 ? kind.slots : []
    readonly property string spot: places.indexOf(place) >= 0 ? place : ""
    readonly property bool split: layers.some(function(row) { return row.kind === tab && row.note !== "" })
    onSpotChanged: { fetch(); if (spot !== "" && !(chosen && chosen.slots.indexOf(spot) >= 0)) choose(tab) }
    function choose(kind) { if (kind !== tab) leaveLink(); tab = kind; for (var i = 0; i < layers.length; i++) if (layers[i].kind === kind && (spot === "" || layers[i].slots.indexOf(spot) >= 0)) { at = layers[i].key; return } at = "" }
    function pick(key) { for (var i = 0; i < layers.length; i++) if (layers[i].key === key) { if (layers[i].kind) { if (layers[i].kind !== tab) leaveLink(); tab = layers[i].kind } at = key; if (layers[i].note) place = layers[i].slots[0]; return } }
    // What a link holds belongs to the kind it was found in. A file that is being added is not left with it: it was asked for.
    function leaveLink() { address.text = ""; if (link && !placing) accel.closeLink() }
    readonly property bool placing: !!link && link.state === "placing"
    function setting(row, name) { for (var i = 0; i < row.params.length; i++) if (row.params[i].name === name) return row.params[i].value; return undefined }
    // Two passes on a stack are not always two made: the engine says where they come to one.
    function onePass(row) { return setting(row, "two_pass") === true && row.notes.indexOf("one_pass") >= 0 }
    // No count of the second pass goes with these steps of the first one.
    function barred(row) { return ready && view.second ? view.second.indexOf(setting(row, "steps")) < 0 : onePass(row) }
    // The sizes of a first pass as the other makers have them, for one that makes no second.
    function anySizes() { return {name: "upscale", type: "choice", choices: Object.keys(view.sizes || {}).map(Number), sizes: view.sizes} }
    function twice(row) { return setting(row, "two_pass") === true && !onePass(row) }
    function stepsOf(row) {
        var first = setting(row, "steps")
        if (first === undefined) return ""
        return twice(row) ? t("{a} + {b} steps", "{a} + {b} 步", {a: first, b: setting(row, "refine_steps")}) : t("{a} steps", "{a} 步", {a: first})
    }
    function shortOf(row) {
        var first = setting(row, "steps")
        if (unnamed === row.id && first !== undefined) return stepsOf(row)
        return (row.name || "") + (first === undefined ? "" : " " + (twice(row) ? first + " + " + setting(row, "refine_steps") : first))
    }
    // The counts of the first pass that this maker makes a second one after: `view.second`, as the engine has them.
    readonly property string secondWords: { var at = ready && view.second ? view.second : []; return !at.length ? t("No second pass", "不支持二采") : at.length > 2 ? t("Needs a first pass of at least {n} steps", "一采至少 {n} 步时可用", {n: at[0]}) : t("Only with a first pass of {n} steps", "仅一采 {n} 步时可用", {n: at.join(t(" or ", " 或 "))}) }
    FontMetrics { id: labelFont; font.family: backend.fontFamily; font.pixelSize: 18; font.weight: Font.Bold }
    function roomy(words) { return labelFont.advanceWidth(words) <= 150 }        // beside the pyramid, clear of the list; one without a maker says "steps" at any length
    // The makers' names stay as they write them; the one way of sampling without a maker has a name in every language.
    function called(name) {
        var bits = /^([\d.]+)-bit$/.exec(name || "")
        return name === "Original" ? t("Original", "原版") : bits ? t("{n}-bit", "{n} 位", {n: bits[1]}) : name
    }
    function sizeOf(bytes) { return bytes < 1e11 ? win.gb(bytes) : Math.round(bytes / 1e9) + "\u00a0GB" }       // a whole model is told in whole GB
    function titleOf(row) { var steps = stepsOf(row); return unnamed === row.id && steps ? steps : (called(row.name) || t("Unknown", "认不出的配件")) + (steps ? " " + steps : "") }
    // What takes the steps: the model's own way (""), or one a plugin brings.
    readonly property var samplers: ready && view.samplers ? view.samplers : null
    readonly property string samplerName: { var found = samplers ? samplers.choices.filter(function(one) { return one.id === samplers.value })[0] : undefined; return found ? found.name : "" }
    function placeOf(row) {
        if (row.places.length < 2 || row.slots.length === row.places.length) return ""
        return row.slots[0] === "attention_window" ? t("Local", "局部") : row.slots[0] === "attention_global" ? t("Global", "全局") : ""
    }
    // Whose the pieces in the lists are, and under which licence: one paragraph each in the window of the licences.
    readonly property var makers: ready && view.makers ? view.makers : []
    // The sets that plugins bring; none where no plugin has one that can be used here.
    readonly property var brought: ready && view.brought ? view.brought : []
    // What a plugin says in several languages, in the window's own: that one, its language without the country, then English, then
    // whatever its author wrote (not with `plain`: what has a plain form beside it, as a plugin's name).
    function saidIn(said, plain) {
        if (!said) return undefined
        var short_ = uiLanguage.split("-")[0], tags = [uiLanguage, short_].concat(Object.keys(said).filter(function(one) { return one.split("-")[0] === short_ }), ["en"], plain ? [] : Object.keys(said))
        for (var i = 0; i < tags.length; i++) if (said[tags[i]] !== undefined) return said[tags[i]]
        return undefined
    }
    readonly property var loading: ready ? view.loading : null
    readonly property var link: ready && view.link ? view.link : null
    readonly property int percent: loading && loading.bytes > 0 ? Math.min(99, Math.floor(100 * loading.done / loading.bytes)) : 0
    function busyOf(row) { return coming(row.id) && row.bytes > 0 && !page.small ? percent + "%" : "" }          // how far; its card says what it waits for
    function coming(id) { return !!loading && loading.ids.indexOf(id) >= 0 }        // whether it is one of those on their way
    function getting() {
        return !loading ? "" : loading.state === "paused" ? t("Paused", "已暂停") : loading.state === "failed" ? t("Not finished", "未完成")
             : loading.reason === "offline" ? t("Waiting for a network", "等待网络") : t("Downloading {n}%", "下载中 {n}%", {n: percent})
    }

    // ---- words -------------------------------------------------------------------------------------------------
    // Where times are measured here they alone say what is faster: `timed` leaves that half of a line out.
    readonly property bool timed: ready && view.measured === true
    function lineOf(line) {
        if (!line) return ""
        if (line.text !== undefined) return line.text
        switch (line.words) {
        case "scheme.precision.int8": return timed ? t("Works on every card", "所有显卡可用") : t("Fast, works on every card", "快，所有显卡可用")
        case "scheme.precision.fp8": return t("Close to full precision", "接近原始精度")
        case "scheme.model.reads": return t("Generating reads a lot from the disk. Reading hardly affects how long an SSD lasts.", "生成时会大量读取硬盘。读取几乎不影响固态硬盘的寿命。")
        case "scheme.precision.bf16": return t("Full precision, steadiest picture", "原始精度，画面最稳")
        case "scheme.attention.sage2": return timed ? "" : t("The fastest", "最快")
        case "scheme.attention.torch-flash": return timed ? t("Works almost everywhere", "兼容性最好") : t("Works almost everywhere, a little slower", "兼容性最好，慢一些")
        case "scheme.attention.sparse": return t("Only works on videos of 9–10 s with a second pass", "只对 9–10 秒、打开二采的视频起作用")
        case "scheme.attention.cudnn": return t("Comes with NVIDIA cards", "NVIDIA 显卡自带")
        case "scheme.attention.fa2": case "scheme.attention.fa4": return t("Closest to the original picture", "画面最接近原版")
        // Nothing is said of how a maker's steps look: that is for the films to show.
        case "scheme.sampler.plain": case "scheme.sampler.h3-plain": return t("Without acceleration", "不加速")
        case "scheme.added": return t("Added by you", "自己添加的")
        case "scheme.step_cache.easycache-av": return t("Takes almost no memory", "几乎不占内存")
        case "scheme.step_cache.fbcache": return t("Works out a little, then decides what to skip", "先算一部分，再决定跳过哪几步")
        }
        return ""
    }
    readonly property string maker: { for (var i = 0; i < layers.length; i++) if (layers[i].kind === "sampler") return called(layers[i].name) || ""; return "" }      // whose steps are on
    readonly property var model: { for (var i = 0; i < layers.length; i++) if (layers[i].kind === "model") return layers[i]; return null }
    // The one line about the chosen piece, below the list. With one precision there is nothing to tell apart.
    function sayOf(row) { return row.kind === "precision" && rowsOf("precision").length === 1 || row.kind === "model" && (!fetched(row.bytes) || coming(row.id) && loading.state !== "failed") ? "" : row.line && row.line.words === "scheme.step_cache.plugin" ? t("From the plugin \"{plugin}\"", "来自插件“{plugin}”", {plugin: pluginOf(row.id)}) : lineOf(row.line) }
    // What choosing it fetches, the model it needs with it: the newer figures are the pyramid's. What is made here from files of
    // this computer counts as a byte short until then (model_providers.Beside): no size is said of that, and it is not a download.
    function fetched(bytes) { return bytes < 8 ? 0 : bytes }
    function toFetch(row) {
        var on = layerOf(row.id)
        return fetched(on ? on.bytes : row.bytes) + (tab === "sampler" && !row.with_model && model ? fetched(model.bytes) : 0)
    }
    function why(code) {
        switch (code) {
        case "kernel": return t("A component is missing", "缺少组件")
        case "machine": return t("Does not support this graphics card", "不支持这张显卡")
        case "not_installed": case "not_offered": case "planned": return t("Cannot be installed in this version", "当前版本不能安装")
        case "card_50": return t("Needs a GeForce RTX 50 series card", "需要 50 系显卡")
        case "plugin_off": return t("Plugin is off", "插件已关闭")
        case "plugin_stopped": return t("Plugin cannot be used now", "插件现在不能使用")
        case "plugin_removed": return t("Plugin uninstalled", "插件已卸载")
        case "failed": return t("Failed twice in a row", "连续两次没有成功")
        case "needs": return t("Does not go with this level", "和这一档配不上")
        case "misplaced": return t("Does not work with {model}", "不适用于 {model}", {model: modelName})
        }
        return t("Cause not confirmed", "未能确认原因")
    }
    readonly property string modelName: (layers.filter(function(row) { return row.slots && row.slots.indexOf("model") >= 0 })[0] || {}).name || "MiniMax H3"
    // ---- what keeps the set from being used: `reason`, and of the piece that does: `piece`, `other`, `kind` ----
    readonly property bool useless: ready && installed && (apply.state === "cannot" || apply.state === "away")
    readonly property var cause: apply.piece || ({id: "", name: ""})
    // What a person named is not told outside this computer: a problem is open to everybody. `told`: for one.
    readonly property string ownWords: "LoRA (" + t("Added by you", "自己添加的") + ")"
    function isBrought(id) { return /^plugin\//.test(id || "") }
    function isOwn(id) { return /^user\//.test(id || "") }
    function causeWords(told) {
        var piece = told && isOwn(cause.id) ? ownWords : told && isBrought(cause.id) ? t("Plugin", "插件") : called(cause.name || ""), set = sets.filter(function(row) { return row.id === view.level })[0]
        var said = {piece: piece, plugin: pluginOf(cause.id), model: modelName, other: told && isOwn(apply.other_id) ? ownWords : called(apply.other || ""), kind: kindWords[(kindOf(apply.kind) || {}).id] || "", level: told && !setWords[view.level] ? "…" : nameOfSet(set || {id: view.level})}
        switch (apply.reason) {
        case "unknown": case "unreadable": return t("This version of FreeVideo does not recognize one piece of this set", "当前版本不能识别这套加速里的一件")
        case "empty": if (said.kind) return t("No option for \"{kind}\" works on this computer", "这台电脑上没有可用的{kind}", said)
            break
        case "plugin_off": return told ? t("Plugin is off", "插件已关闭") : said.plugin ? t("{piece} comes from the plugin \"{plugin}\", which is off", "{piece} 来自插件“{plugin}”，插件已关闭", said) : t("The plugin that provides {piece} is off", "提供 {piece} 的插件已关闭", said)
        case "plugin_stopped": return told ? t("Plugin cannot be used now", "插件现在不能使用") : said.plugin ? t("{piece} comes from the plugin \"{plugin}\", which cannot be used now", "{piece} 来自插件“{plugin}”，插件现在不能使用", said) : t("The plugin that provides {piece} cannot be used now", "提供 {piece} 的插件现在不能使用", said)
        case "plugin_removed": return told ? t("Plugin uninstalled", "插件已卸载") : said.plugin ? t("{piece} comes from the plugin \"{plugin}\", which was uninstalled", "{piece} 来自插件“{plugin}”，插件已卸载", said) : t("The plugin that provides {piece} was uninstalled", "提供 {piece} 的插件已卸载", said)
        case "failed": if (piece) return t("{piece} failed twice in a row and was turned off", "{piece} 连续两次没有成功，已停用", said)
            break
        case "lost_needs": case "needed": if (piece) return t("Another piece that {piece} needs is not in use", "{piece} 需要的另一件没有换上", said)
            break
        case "against": if (piece && said.other) return t("{piece} cannot be used with {other}", "{piece} 不能和 {other} 一起用", said)
            break
        case "needs": if (piece && said.level) return t("{piece} cannot be used at the level \"{level}\"", "{piece} 不能用在“{level}”这一档", said)
            break
        case "card_50": if (piece) return t("{piece} needs a GeForce RTX 50 series card", "{piece} 需要 50 系显卡", said)
            break
        case "machine": if (piece) return t("{piece} does not support this graphics card", "{piece} 不支持这张显卡", said)
            break
        case "kernel": if (piece) return t("This computer lacks a component that {piece} needs", "这台电脑缺少 {piece} 需要的组件", said)
            break
        case "not_installed": case "not_offered": case "planned": if (piece) return t("This version of FreeVideo cannot install {piece}", "当前版本不能安装 {piece}", said)
            break
        case "misplaced": if (piece) return t("{piece} does not work with {model}", "{piece} 不适用于 {model}", said)
            break
        case "params": case "second_steps": if (piece) return t("The steps or settings of {piece} cannot be used", "{piece} 的步数或设置不能使用", said)
            break
        }
        // One that nothing here has words for is said as well, and the report names it.
        return piece ? t("{piece} cannot be used. The cause could not be confirmed", "{piece} 无法使用，未能确认原因", said)
                     : t("This set cannot be used. The cause could not be confirmed", "这套加速无法使用，未能确认原因")
    }
    readonly property string nextStep: apply.state === "cannot" && ["mend", "restore", "plugin"].indexOf(apply.next) >= 0 ? apply.next : "retry"
    readonly property string nextWords: reading ? t("Checking…", "正在检查…") : nextStep === "plugin" ? t("Turn on plugin", "开启插件") : nextStep === "mend" ? t("Use compatible options", "换成可用的") : nextStep === "restore" ? t("Restore default", "恢复默认") : t("Retry", "重试")
    // The report names the cause as the program has it, whatever was said of it above.
    readonly property string problemLine: apply.state === "cannot" ? unstopped(causeWords(true)) : apply.state === "lost" && isOwn(cause.id) ? t("The file of {piece} cannot be found", "{piece} 的文件找不到了", {piece: ownWords})
        : apply.state === "away" ? unstopped(apply.missing ? t("The folder \"{name}\" is missing", "文件夹“{name}”不在了", {name: "…"}) : win.diskProblem("disconnected", "…")) : line
    readonly property string problemText: problemLine + "\n" + ["state=" + apply.state, "reason=" + (apply.reason || "-"), "piece=" + (isBrought(cause.id) ? "plugin" : cause.id || "-"), "level=" + (setWords[view.level] ? view.level : "own")].concat((apply.all || []).map(function(one) { return (isBrought(one.id) ? "plugin" : one.id || "-") + "=" + one.why })).join(" ")
    readonly property string problemTitle: t("Speed page: {sentence}", "加速页：{sentence}", {sentence: problemLine})
    // What a link holds, and why a file of it cannot be used or a link could not be read.
    function newerWords(n) {
        return n === 1 ? t("1 piece needs a newer FreeVideo and was left out", "有 1 件要更新 FreeVideo 才能使用，这次没有换上")
                       : t("{n} pieces need a newer FreeVideo and were left out", "有 {n} 件要更新 FreeVideo 才能使用，这次没有换上", {n: n})
    }
    function siteOf(host) { return host === "modelscope" ? t("ModelScope", "魔搭") : "Hugging Face" }
    function linkWhy(code) {
        switch (code) {
        case "gone": return t("The file is no longer there", "找不到这个文件")
        case "disk_space": return t("Not enough disk space to add it", "磁盘空间不够，未能添加")
        case "not_writable": return t("The LoRA folder cannot be written to", "LoRA 文件夹不能写入")
        case "changed": return t("The file was just changed. Choose it again", "文件刚刚改过，请重新选择")
        case "no_folder": return t("The LoRA folder cannot be found", "找不到 LoRA 文件夹")
        case "taken": return t("Security software on this computer is blocking this file", "这台电脑的安全软件拦下了这个文件")
        case "bad_name": return t("This file name cannot be used", "这个文件名不能使用")
        case "unreadable": case "incomplete": case "empty": case "checksum": return t("This file could not be read", "这个文件读取不了")
        case "image": return t("This LoRA is for images", "这是做图片用的 LoRA")
        case "other-model": return t("This LoRA was made for another model", "这个 LoRA 是给别的模型做的")
        case "whole": case "packed": return t("A whole model. Only LoRA files can be added", "这是整套模型，目前只能添加 LoRA")
        case "steps": case "unsupported": return t("This LoRA is not supported yet", "暂时不支持这个 LoRA")
        case "layers": return t("This LoRA can't be used with INT8.", "这个 LoRA 不能和 INT8 一起用")
        case "acceleration": return t("Only works with its own model weights", "要配它自己的模型权重才能使用")
        case "sign_in": return t("This repository can only be downloaded after a sign-in", "这个仓库要登录后才能下载")
        case "bad_url": case "not_repo": case "not_https": case "private_address": return t("This address is not known. Use a Hugging Face or ModelScope link", "认不出这个地址，请用 Hugging Face 或魔搭的链接")
        case "not_found": return t("Nothing was found at this link", "这个链接下没有找到文件")
        case "nothing": case "carries_code": case "not_safetensors": return t("There is no .safetensors file here", "这里没有 .safetensors 文件")
        case "unreachable": case "connection": return t("No network", "没有网络")
        case "server": case "certificate": case "busy": case "failed": case "redirects": case "too_much": case "no_checksum": return t("The link could not be read from the site", "未能从网站读取这个链接")
        }
        return t("This LoRA cannot be used", "此 LoRA 无法使用")
    }
    // Only a link is asked for again: a file of this computer has no address here, and is chosen again with its key.
    readonly property bool linkAgain: !!link && link.state === "failed" && !!link.address && ["unreachable", "connection", "server", "certificate", "busy", "failed"].indexOf(link.reason) >= 0
    function together(names) { return names.length === 2 ? t("{a} and {b}", "{a}、{b}", {a: names[0], b: names[1]}) : names.join(t(", ", "、")) }
    function hitchOf(id) {
        var found = apply.state === "cannot" ? (apply.all || []).filter(function(one) { return one.id === id })[0] : undefined
        return found ? whyNot({why: found.why, against: cause.id === id ? apply.other || "" : ""}) : ""
    }
    function whyNot(row) {
        if (row.why === "against") return t("Not together with {piece}", "不能和 {piece} 一起用", {piece: called(row.against)})
        if (row.why === "planned" && row.lacks) return t("{set} uses {piece}, which cannot be installed yet", "{set}用 {piece}，暂时还不能安装", {"set": nameOfSet(row), piece: row.lacks})
        return row.why === "not_installed" && row.lacks ? t("{set} uses {piece}, which cannot be changed yet", "{set}用 {piece}，暂时还不能更换", {"set": nameOfSet(row), piece: row.lacks}) : why(row.why)
    }
    function span(seconds) {
        var v = seconds < 120 ? Math.round(seconds) : seconds < 600 ? Math.round(seconds / 5) * 5 : seconds < 7200 ? Math.round(seconds / 60) * 60 : Math.round(seconds / 600) * 600
        var h = Math.floor(v / 3600), m = Math.floor(v % 3600 / 60), s = v % 60, parts = []
        if (h) parts.push(t("{n} h", "{n} 小时", {n: h}))
        if (m) parts.push(t("{n} min", "{n} 分钟", {n: m}))
        if (s || !parts.length) parts.push(t("{n} s", "{n} 秒", {n: s}))
        return parts.slice(0, 2).join(" ")
    }
    // How long a video is, to the second, as the Create page writes it; `span` is about waiting and rounds.
    function lasting(n) {
        var h = Math.floor(n / 3600), m = Math.floor(n % 3600 / 60), s = n % 60, parts = h ? [t("{n} h", "{n} 小时", {n: h})] : []
        if (m && s) parts.push(t("{minutes} min {seconds} s", "{minutes} 分 {seconds} 秒", {minutes: m, seconds: s}))
        else if (m) parts.push(t("{minutes} min", "{minutes} 分钟", {minutes: m}))
        else if (s || !h) parts.push(t("{n} s", "{n} 秒", {n: s}))
        return parts.join(" ")
    }
    // Beside the name of the disk or folder it is about.
    function placeProblem(problem) {
        switch (problem) {
        case "fat32": return t("Can't store files over 4 GB", "不能存放 4 GB 以上的文件")
        case "disconnected": return t("Not connected", "没有连接")
        case "missing": return t("Folder missing", "文件夹不在了")
        case "read-only": return t("Read-only", "不能写入")
        }
        return ""
    }
    // One row for each maker, with every number of steps of theirs: the recommended one first, the many steps of the original last.
    function makersOf(rows) {
        var found = [], named = {}
        rows.forEach(function(row, i) {
            var key = row.own || row.steps === undefined || row.steps === null ? row.id : "name:" + row.name
            if (!named[key]) { named[key] = {rows: [], at: i}; found.push(named[key]) }
            named[key].rows.push(row)
        })
        function rank(one) { var most = one.rows[0].steps || 0; return one.rows.some(function(row) { return row.recommended }) ? -1 : most > 12 ? 100 : 12 - most }
        found.forEach(function(one) { one.rows.sort(function(a, b) { return b.steps - a.steps }) })
        if (tab === "sampler") found.sort(function(a, b) { return rank(a) - rank(b) || a.at - b.at })
        return found.map(function(one) { return one.rows })
    }
    // Five rows of a kind are seen at once, and those after them open under "More"; one alone is not worth a fold. What is on, in use or
    // the person's own is seen wherever it stands. While it is open the rows stay where they are: what is clicked there goes up among
    // the others when it is closed again. The page in the browser does the same (view.ts foldOf).
    property var unfolded: null             // {tab, kept}: the kind whose others are open, and what was seen as it was opened
    function stays(row) { return row.own === true || row.used === true || row.here.length > 0 || row.id === wished || tower.some(function(one) { return one.id === row.id }) }
    function foldOf(makers) {
        var kept = unfolded && unfolded.tab === tab ? unfolded.kept : null
        var seen = makers.map(function(rows, i) { return i < 5 || rows.some(function(row) { return kept ? kept.indexOf(row.id) >= 0 : page.stays(row) }) })
        var rest = makers.filter(function(_, i) { return !seen[i] })
        return rest.length < 2 ? {first: makers, rest: []} : {first: makers.filter(function(_, i) { return seen[i] }), rest: rest}
    }
    // Beside others with other steps, how long a video takes with it says more than by how much it is faster: by this computer's own videos made with it, else nothing.
    function lasts(row) {
        if (row.family && row.bytes > 0) return t("Download needed · {total} GB", "需下载 · {total} GB", {total: (row.bytes / 1e9).toFixed(row.bytes < 1e11 ? 1 : 0)})
        if (!view.measured || row.seconds === undefined || row.seconds === null) return ""
        var time = span(Math.max(1, row.seconds))
        return row.sure === true ? time : t("about {time}", "约 {time}", {time: time})
    }
    function apart(row) {
        if (row.delta == null || !view.measured) return ""
        var by = Math.abs(row.delta) < 1 ? "" : span(Math.abs(row.delta))
        if (!by) return ""
        return row.delta < 0 ? t("{time} faster", "快 {time}", {time: by}) : t("{time} slower", "慢 {time}", {time: by})
    }
    function sayItem(item) {
        var name = called(item.name) || "", other = called(item.other_name) || ""
        switch (item.code) {
        case "replaced": if (item.slot === "step_cache") return t("{new} takes the place of {old}: both skip steps, only one can be used", "{new} 换下 {old}：都是跳步，只能用一个", {"new": other, old: name})
            // Not in use before its files are here and the key below was pressed, where one has to be.
            return view.apply.state !== "same" || view.layers.some(function(row) { return row.bytes > 0 }) ? t("Selected {maker}", "已选 {maker}", {maker: other}) : t("Changed to {maker}", "已换成 {maker}", {maker: other})
        case "came_along": return t("{piece} comes with {cause}", "{piece} 跟着 {cause} 一起换上", {piece: name, cause: other})
        case "went_along": if (item.instead) return t("{cause} cannot be used with {piece}. Switched to {new}", "{cause} 不能和 {piece} 一起用，已换成 {new}", {piece: name, cause: other, "new": called(item.instead)})
            return t("{piece} does not go with {cause} and was taken off", "{piece} 和 {cause} 不能一起用，已去掉", {piece: name, cause: other})
        case "against": return t("Not together with {piece}", "不能和 {piece} 一起用", {piece: name})
        case "changed": return t("{piece} was set to match {cause}", "{piece} 按 {cause} 调好了", {piece: name, cause: other})
        case "placed": return item.slot === "attention_window" ? t("{piece} is used for Local; Global still uses {other}.", "{piece} 用在局部，全局仍用 {other}。", {piece: name, other: other})
            : t("{piece} is used for Global; Local still uses {other}.", "{piece} 用在全局，局部仍用 {other}。", {piece: name, other: other})
        case "mended": return t("{old} was replaced with {new}", "已把 {old} 换成 {new}", {old: name, "new": other})
        case "mended_all": return t("{n} pieces were replaced", "已换成可用的 {n} 件", {n: item.n})
        case "set_back": return t("The settings of {piece} are back to their defaults", "{piece} 的设置已恢复默认", {piece: name})
        case "level_back": return t("This level is back to its default", "已恢复这一档的默认")
        case "required": return t("One of these has to stay. Choose another to replace it", "这一类要留一件，点别的就会替换")
        case "taken": return t("{piece} was taken off", "已去掉 {piece}", {piece: name || t("Unknown", "认不出的配件")})
        case "dropped": return t("Taken off the list", "已从列表移除")
        case "added": return t("{piece} was added", "已添加 {piece}", {piece: name})
        case "added_in_use": return t("A quality level uses it. Change that level first", "有一档正在用它，先在那一档里换掉再移除")
        case "code_worn": return name ? t("\"{name}\" is on the page", "已换上“{name}”", {name: name}) : t("The set from this code is on the page", "已换上这个分享码")
        case "some_worn": return item.n === 1 ? t("One piece is on the page", "已换上 1 件") : t("{n} pieces are on the page", "已换上 {n} 件", {n: item.n})
        case "code_bad": return t("This share code is not complete. Copy the whole code again", "这个分享码不完整，请重新复制整个码")
        case "code_long": return t("This is not a FreeVideo code", "这不是 FreeVideo 的分享码")
        case "code_newer": return t("This code was made by a newer FreeVideo", "这个码来自更新的 FreeVideo")
        case "not_saved": return t("Could not be saved. Check the free disk space", "没有保存，请检查磁盘空间")
        case "left_newer": return newerWords(item.n)
        case "set_dropped": return t("\"{name}\" failed twice in a row and was turned off. Videos that ask for it are made as \"{light}\" until it is turned on again.", "“{name}”连续两次没有成功，已停用。重新启用以前，选它的视频按“{light}”生成。", {name: nameOfSet({id: item.level, name: item.name}), light: setWords.light})
        case "not_started": return t("The download did not start", "下载未能开始")
        }
        return why(item.why || item.code)
    }

    // One level was changed and others of the five are not like it, or they were asked for too: word for word what the web page says
    // (aloneWords in app/src/settings/accel/words.ts).
    function othersToo(alone) { return !alone.done && alone.others.length > 0 }
    // What a change says besides that something was changed: what came off with it, or where it is used.
    function besidesWords() {
        var row = view.said.items.filter(function(item) { return item.slot !== "model" && (item.code !== "replaced" || item.slot === "step_cache") })[0]
        return row ? sayItem(row) : ""
    }
    // `brief`: which levels were changed and nothing more, where there is no room for the rest.
    function sayAlone(alone, first, brief) {
        function name(id) { return nameOfSet(sets.filter(function(row) { return row.id === id })[0] || {id: id}) }
        function names(ids) { return together(ids.map(name)) }
        var out = alone.kept_out.filter(function(row) { return (row.name || "") === (alone.kept_out[0].name || "") }), changed = alone.changed || [], broke = alone.broke || [], lost = alone.became[0], piece = called(alone.name) || "", said = []
        var ours = sets.filter(function(row) { return !row.own }).map(function(row) { return row.id })
        // Counts and caches go only to the levels that are made the same way.
        var some = (alone.kind === "steps" || alone.kind === "step_cache") && ours.some(function(id) { return id !== alone.level && changed.indexOf(id) < 0 })
        if (alone.done) {
            if (out.length) { var left = {level: names(out.map(function(row) { return row.level })), piece: called(out[0].name) || piece}
                said.push(out.length > 1 ? t("{level} were not changed; they cannot use {piece}", "{level}没有换，不能用 {piece}", left) : t("{level} was not changed; it cannot use {piece}", "{level}没有换，不能用 {piece}", left)) }
            if (alone.waits.length) said.push(waitWords(alone, names(alone.waits)))
            else if (broke.length) said.push(broke.length > 1 ? t("{level} were not changed; the download did not finish", "{level}没有换，下载未完成", {level: names(broke)}) : t("{level} was not changed; the download did not finish", "{level}没有换，下载未完成", {level: names(broke)}))
            else if (!out.length && !some) said.push(ours.length === 5 ? t("All five levels were changed", "五档都换了") : t("All levels were changed", "各档都换了"))
            else if (!out.length && changed.length) said.push(changed.length > 1 ? t("{level} were changed too; the others keep their steps", "{level}也换了，其余的步数不变", {level: names(changed)}) : t("{level} was changed too; the others keep their steps", "{level}也换了，其余的步数不变", {level: names(changed)}))
        }
        var all = !said.length || !out.length && !alone.waits.length && !broke.length
        if (!said.length) said.push(t("Only {level} was changed", "只换了{level}", {level: name(alone.level)}))
        if (brief) return said.length > 1 ? said.map(function(one) { return one + t(".", "。") }).join(t(" ", "")) : said[0]
        if (lost && all) said.push(becameWords(alone.became.filter(function(row) { return row.what === lost.what && row.n === lost.n && row.m === lost.m }).map(function(row) { return name(row.level) }), piece, lost))
        if (view.queued) said.push(t("Videos already waiting stay as they are", "已排队的视频不变"))
        var same = alone.same || []
        if (piece && same.length > 1 && !alone.waits.length) said.push(t("{level} are the same with {piece}", "{level}用 {piece} 时相同", {level: t("{a} and {b}", "{a}和{b}", {a: same.slice(0, -1).map(name).join(t(", ", "、")), b: name(same[same.length - 1])}), piece: piece}))
        said = [first || ""].concat(said).filter(Boolean)
        return said.length > 1 ? said.map(function(one) { return /[.。]$/.test(one) ? one : one + t(".", "。") }).join(t(" ", "")) : said[0]
    }
    function waitWords(alone, level) {
        var size = alone.waits_bytes && fetched(alone.waits_bytes) ? win.gb(alone.waits_bytes) : "", many = alone.waits.length > 1
        if (size && alone.waits.length >= 4) return t("The other levels need {size} and change when the download is done", "其他档要下载 {size}，完成后换上", {size: size})
        if (!size) return many ? t("The others were changed; {level} change when the download is done", "其余都换了，{level}下载完成后换上", {level: level}) : t("The others were changed; {level} changes when the download is done", "其余都换了，{level}下载完成后换上", {level: level})
        return many ? t("The others were changed; {level} need {size} and change when the download is done", "其余都换了，{level}要下载 {size}，完成后换上", {level: level, size: size})
            : t("The others were changed; {level} needs {size} and changes when the download is done", "其余都换了，{level}要下载 {size}，完成后换上", {level: level, size: size})
    }
    function becameWords(rows, piece, row) {
        function times(n) { return Number(n || 0).toLocaleString(Qt.locale(uiLanguage), "f", n % 1 ? 1 : 0) }
        var many = rows.length > 1, level = together(rows)
        switch (row.what) {
        case "second_on": return many ? t("With {piece}, {level} now have a second pass that upscales {n} times", "换成 {piece} 后，{level}多了二采，放大 {n} 倍", {piece: piece, level: level, n: times(row.n)})
            : t("With {piece}, {level} now has a second pass that upscales {n} times", "换成 {piece} 后，{level}多了二采，放大 {n} 倍", {piece: piece, level: level, n: times(row.n)})
        case "second_off": return many ? t("With {piece}, {level} have no second pass", "换成 {piece} 后，{level}不做二采", {piece: piece, level: level}) : t("With {piece}, {level} has no second pass", "换成 {piece} 后，{level}不做二采", {piece: piece, level: level})
        case "size": return t("With {piece}, the second pass of {level} upscales {n} times instead of {m}", "换成 {piece} 后，{level}的二采放大 {n} 倍，原来是 {m} 倍", {piece: piece, level: level, n: times(row.n), m: times(row.m)})
        }
        return ""
    }

    // ---- what the wardrobe shows -------------------------------------------------------------------------------
    // Every list comes with the view it belongs to: none is ever drawn beside another state of the pyramid. What is asked for is
    // only which of the two places the next piece is for.
    readonly property var lists: ready && view.lists ? view.lists : ({})
    function rowsHave(id) { return (lists[tab] || []).some(function(row) { return row.id === id }) }
    function fetch() { if (ready && kind) accel.options(kind.id, false, spot ? [spot] : []) }
    // What nothing done here could make usable is no choice: it is listed only while it is on, and says why.
    readonly property var never: ["kernel", "machine", "card_50", "not_installed", "not_offered", "plugin_off", "plugin_stopped", "plugin_removed"]
    function rowsOf(kind) { var rows = (lists[kind] || []).filter(function(row) { return row.can || row.here.length || never.indexOf(row.why) < 0 }); return rows.filter(function(row) { return row.can || row.here.length }).concat(rows.filter(function(row) { return !row.can && !row.here.length })) }
    Connections {
        target: accel
        function onLinkAdded(id) { address.text = ""; if (page.tab === page.kindOf("sampler").id) page.at = id }      // another kind was opened meanwhile: that stays
        function onRefused() { page.asked = page.waiting = saving.going = false; if (page.apply.short > 0) blink.restart() }
        function onCodeReady(uid, code) {
            if (!code.text) return
            backend.copy(code.text)
            toast.say(code.left_out.length === 1 ? t("Code copied, without {name}: it is only on this computer.", "分享码已复制，不包括 {name}：它只在这台电脑上。", {name: code.left_out[0]})
                : code.left_out.length ? t("Code copied, without {n} files that are only on this computer.", "分享码已复制，不包括 {n} 个只在这台电脑上的文件。", {n: code.left_out.length}) : t("Copied {code}", "已复制 {code}", {code: code.text}))
        }
    }
    property int heard: -1
    // The properties made from `view` may still hold what it was before: only `view` itself is read here.
    onViewChanged: {
        if (view.ready !== true) return
        if (wished && !(view.acts < wishedAct) && !view.layers.some(function(row) { return row.id === wished })) unwish()
        if (next && !(view.acts < wishedAct)) { next = null; unmet.stop() }
        var alone = view.alone || null, about = alone ? JSON.stringify(Object.assign({}, alone, {others: 0})) : ""
        if (alone && about !== aloneSaid && heard >= 0) {       // said once for what it is about, in place of "Changed to …" and "Changed"
            var besides = view.said.serial !== heard ? besidesWords() : ""
            heard = view.said.serial; asked = false
            toast.tell(sayAlone(alone, besides), othersToo(alone), view.can_undo === true, sayAlone(alone, "", true))
        } else if (view.said.serial !== heard) {
            var first = heard < 0; heard = view.said.serial
            if (!first && pasting.opened && view.said.items.length && view.said.items[0].code.indexOf("code_") === 0) pasting.wrong = sayItem(view.said.items[0])
            else if (!first && view.said.items.length) {
                var code = view.said.items[0].code, whole = code === "added" || code === "dropped"      // these take the list along
                toast.say(view.said.items.map(sayItem).filter(function(text, i, all) { return all.indexOf(text) === i }).slice(0, 2).join(t("; ", "；")), !whole && view.can_undo && !code.match(/^(code_(?!worn)|not_|required|added_in_use|set_)/), whole)
            } else if (!first) toast.opacity = 0          // something else was done: what was said of the change before is over
        }
        aloneSaid = about
        if (pasting.opened && pasting.hurried && view.code && !view.code.waits) pasting.wear(view.code)
        land()
        if (couldRestore && !view.can_restore && toast.restore) toast.opacity = 0      // the set is back: nothing is left to undo there
        couldRestore = view.can_restore
        var now = view.apply.state
        if (stateBefore && stateBefore !== "same" && now === "same" && asked) { asked = false; toast.say(view.queued ? t("Changed. Videos already waiting stay as they are.", "已更换。已排队的视频不变。") : t("Changed", "已更换")) }
        stateBefore = now
    }
    property string stateBefore: ""
    property string aloneSaid: ""
    property bool asked: false
    property bool couldRestore: false

    onVisibleChanged: visible ? accel.open() : accel.close()
    Component.onCompleted: if (visible) accel.open()

    readonly property int cardHigh: !small ? 53 : wardrobe.fold ? wardrobe.fold.high : 46

    // ---- dragging: one piece at a time, from the wardrobe or the pyramid ---------------------------------------
    QtObject {
        id: dragger
        property var held: null         // {key, title, has, x0, y0}
        function press(key, title, has, area, mouse) { var p = area.mapToItem(page, mouse.x, mouse.y); held = {key: key, title: title, has: has, x0: p.x, y0: p.y} }
        function follow(area, mouse) {
            if (!held) return
            var p = area.mapToItem(page, mouse.x, mouse.y)
            if (!stage.drag && Math.hypot(p.x - held.x0, p.y - held.y0) < 6) return
            var q = page.mapToItem(stage, p.x, p.y), seat = 0
            while (seat < page.layers.length && page.kindOrder.indexOf(page.layers[seat].kind) <= page.kindOrder.indexOf(page.tab)) seat++
            stage.drag = {key: held.key, title: held.title, has: held.has, x: q.x, y: q.y, seat: seat, inside: q.x > -20 && q.x < stage.width * .86 && q.y > -30 && q.y < stage.height + 30}
        }
        function drop() {
            var drag = stage.drag; held = null
            if (!drag) return false
            stage.letGo = !drag.has && drag.inside
            stage.drag = null
            if (!drag.has && drag.inside) page.putOn(drag.key)
            else if (drag.has && !drag.inside) page.takeOff(drag.key)
            return true
        }
        function cancel() { held = null; stage.drag = null }
    }
    function putOn(id) { wish(id); if (spot) accel.put(spot, id, [spot]); else accel.put(tab, id) }
    function takeOff(key) { for (var i = 0; i < layers.length; i++) if (layers[i].key === key) { accel.take(layers[i].slots[0], layers[i].id); return } }

    // ---- the page ----------------------------------------------------------------------------------------------
    // Its own colours beside the launcher's: the launcher follows a light system, and so does this page.
    readonly property var tone: theme.lite ? ({
        bright: "#1d1d1f", quiet: "#636368", faint: "#636368", off: "#6b6b70", soft: "#48484d", plain: "#1d1d1f", name: "#55555a", ground: "#f2f2f1",
        key: "#e6e5e1", keyIn: "#fbfbfa", keyOver: "#dcdbd6", over: "#e6e5e1", goOff: "#dcdbd6", goOver: "#2a78ea", goInk: "#ffffff", line: "#c3c2bc", well: "#fbfbfa", wellUp: "#ecebe8",
        wellOn: "#dfe9f8", worn: "#0d6dcc", wornInk: "#ffffff", entryOver: "#ecebe8", sheet: "#fdfdfc", sheetEdge: "#dddcd7", tabs: "#ecebe8",
        tabOn: "#ffffff", field: "#f5f4f2", fieldEdge: "#dddcd7", mark: "#e6e5e1", markOver: "#dad9d4", waits: "#e6e5e1", load: "#d5e2f6",
        loaded: "#9dbff0", choice: "#ecebe8", choiceOver: "#dfded9", veil: "#661d1d1f", good: "#17734f", used: "#17734f", list: "#f3f2ef", listOver: "#e9e8e4",
        listLine: "#dddcd7", toast: "#ffffff", pieceOn: "#e3edfa", pieceOver: "#e3e2dd", take: "#ffffff", takeOver: "#c43a4a", edge: "#a3a3a8",
        wire: "#8a8a90", stepWell: "#ffffff", wellOver: "#f2f6fc"
    }) : ({
        bright: "#ffffff", quiet: "#a3aebc", faint: "#7b8796", off: "#828994", soft: "#c4d4e6", plain: "#dbe3ec", name: "#c5ced9", ground: "#18212c",
        key: "#1a232f", keyIn: "#1a232f", keyOver: "#243040", over: "#1c2531", goOff: "#2a394c", goOver: "#8cc6ff", goInk: "#0b1622", line: "#3a4a5e", well: "#243142", wellUp: "#243142",
        wellOn: "#33445a", worn: "#0d6dcc", wornInk: "#ffffff", entryOver: "#2a3645", sheet: "#1d2632", sheetEdge: "#2a3748", tabs: "#0f1620",
        tabOn: "#2a394c", field: "#111923", fieldEdge: "#263344", mark: "#243142", markOver: "#2f4057", waits: "#1d2632", load: "#24344a",
        loaded: "#3a6ea5", choice: "#263140", choiceOver: "#2f3c4e", veil: "#b8070a0f", good: "#72dcaa", used: "#76d9b3", list: "#19212c", listOver: "#212c3a",
        listLine: "#273240", toast: "#263241", pieceOn: "#203850", pieceOver: "#2c3849", take: "#0f1a27", takeOver: "#ff6b7a", edge: "#7b8796",
        wire: "#5b6c80", stepWell: "#0f1620", wellOver: "#1a2636"
    })
    readonly property color cardInk: theme.raised         // a small key of the launcher; under the pointer one step brighter
    readonly property color quietInk: page.tone.quiet
    readonly property color faintInk: page.tone.faint
    readonly property color offInk: page.tone.off            // all words of a piece that cannot be chosen: its reason reads as well as its name
    // A set of a plugin is in the row as soon as it is pressed; where a file of it is looked at first, that takes a moment.
    property var taken: null                // {name, act}: the one pressed, until the page has done it
    readonly property string arriving: !ready ? "" : view.taking ? view.taking : taken && view.acts < taken.act ? taken.name : ""
    readonly property string arrivingId: "arriving"
    readonly property var sets: !ready ? [] : arriving ? view.sets.concat([{id: arrivingId, name: arriving, own: true, can: true, changed: false, stopped: false}]) : view.sets
    function chooseSet(row, name) {
        if (row.level) { wear(row.level); return }
        accel.wearSet(row.plugin, row.code, name); taken = {name: name, act: accel.asked()}
    }
    readonly property var editing: { for (var i = 0; ready && i < sets.length; i++) if (sets[i].id === view.editing) return sets[i]; return null }
    // The quality levels: the five there are and the person's own. What is changed on the page is changed in the one that is open.
    readonly property string levelId: ready && view.level ? view.level : ""
    property string wishedLevel: ""        // the one just clicked is lit at once
    readonly property string litLevel: arriving ? arrivingId : wishedLevel || levelId
    onLevelIdChanged: if (levelId === wishedLevel || !(view.acts < accel.asked())) wishedLevel = ""
    Timer { id: unworn; interval: 2500; onTriggered: page.wishedLevel = "" }
    function wear(id) { if (id === arrivingId) return; if (id !== litLevel) { wishedLevel = id; unworn.restart(); expect(ready && view.goes ? view.goes.levels[id] : null, id) } accel.wear(id) }
    readonly property var level: { for (var i = 0; i < sets.length; i++) if (sets[i].id === levelId) return sets[i]; return null }
    function saveNew() { var own = page.sets.filter(function(row) { return row.own }).length; page.naming = {count: page.sets.length}; early.begin(); accel.save(t("Mine {n}", "我的 {n}", {n: own + 1})) }
    // The new level is in the row: its name goes on being typed there. Not in the middle of a character that is put together from several keys.
    function land() { if (naming === null || view.sets.length <= naming.count || early.preeditText !== "") return; renaming = view.sets[view.sets.length - 1].id; naming = null }
    // What is typed between the press and the new level's own field, which comes a moment later on a busy computer.
    TextInput {
        id: early
        property bool done: false
        width: 1; height: 1; opacity: 0; maximumLength: 40
        function begin() { text = ""; done = false; forceActiveFocus() }
        onPreeditTextChanged: page.land()
        onAccepted: done = true
        onActiveFocusChanged: if (!activeFocus) text = ""
        Keys.onEscapePressed: { page.naming = null; focus = false }
        Accessible.ignored: true
    }
    readonly property var apply: ready ? view.apply : ({state: "", bytes: 0})
    property var naming: null
    property string renaming: ""
    readonly property var setWords: ({fast: t("Fast", "极速"), light: t("Light", "轻量"), medium: t("Medium", "标准"), high: t("High", "精细"), max: t("Max", "极致")})
    function nameOfSet(row) { return setWords[row.id] || row.name || "" }

    component RoundKey: Button {
        id: round
        property string path: ""
        property string tip: ""
        property bool filled: false
        property bool held: false            // what it opens is open
        property real mark: 18
        implicitWidth: 36; implicitHeight: 36; padding: 0; hoverEnabled: true
        opacity: enabled ? 1 : .3
        background: Rectangle { radius: height / 2; color: round.filled ? round.hovered ? page.tone.keyOver : page.tone.key : (round.hovered || round.held) && round.enabled ? page.tone.over : "transparent"; border.width: round.visualFocus ? 2 : 0; border.color: theme.accentHover }
        contentItem: Item { AccelGlyph { anchors.centerIn: parent; path: round.path; size: round.mark; ink: round.hovered || round.held ? page.tone.bright : page.quietInk } }
        Accessible.name: tip
        FToolTip { visible: round.hovered && round.tip !== "" && !win.dialogShown; text: round.tip }
    }
    readonly property color ground: page.tone.ground
    // A key of the list says "8 steps" where that is short enough in the page's language, else the number: its tab names what it counts.
    FontMetrics { id: stepFont; font.family: backend.fontFamily; font.pixelSize: 13; font.weight: Font.DemiBold }
    FontMetrics { id: usualFont; font.family: backend.fontFamily; font.pixelSize: 12 }
    // Where the column of steps begins: after a short name with the word for the recommended one.
    // In a small window after the longest of our names, all of them in one size; a name the person gave is cut there.
    FontMetrics { id: rowFont; font.family: backend.fontFamily; font.pixelSize: 15; font.weight: Font.DemiBold }
    readonly property real longest: (lists.sampler || []).reduce(function(most, row) { return row.own ? most : Math.max(most, rowFont.advanceWidth(called(row.name) || "")) }, 0)
    readonly property int stepsAt: small ? Math.max(88, Math.min(108, Math.ceil(longest) + 22)) : Math.max(143, Math.min(158, Math.ceil(usualFont.advanceWidth(t("Recommended", "推荐"))) + 64))
    readonly property bool stepWords: !small && stepFont.advanceWidth(t("{a} steps", "{a} 步", {a: 20})) <= 38
    component Fade: Rectangle {     // what runs on under an edge fades there instead of being cut
        id: fade
        property color from
        property color to
        width: 28; height: parent ? parent.height : 0; z: 2
        gradient: Gradient { orientation: Gradient.Horizontal; GradientStop { position: 0; color: fade.from } GradientStop { position: 1; color: fade.to } }
    }
    component Pill: Button {
        id: pill
        property bool strong: false
        property bool line: false
        property int letter: 15
        property color ground: page.tone.key
        implicitHeight: 44; leftPadding: strong ? 26 : 18; rightPadding: leftPadding; hoverEnabled: true
        background: Rectangle {
            radius: height / 2; clip: true
            color: pill.line ? "transparent" : pill.strong ? pill.enabled ? pill.hovered ? page.tone.goOver : theme.accent : page.tone.goOff : pill.hovered ? page.tone.keyOver : pill.ground
            border.width: pill.visualFocus ? 2 : pill.line ? 1 : 0; border.color: pill.visualFocus ? theme.accentHover : page.tone.line
        }
        contentItem: FText { text: pill.text; wrapMode: Text.NoWrap; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
            elide: pill.letter < 15 ? Text.ElideRight : Text.ElideNone; font.pixelSize: pill.letter; font.weight: pill.strong ? Font.Bold : Font.Normal; color: pill.strong && !pill.line && pill.enabled ? page.tone.goInk : pill.enabled ? theme.text : page.quietInk }
    }
    component Sheet: Item {         // what opens over the page; on a light ground a soft shadow lifts it off the cards, as every dialog's here
        id: sheet
        property real radius: 18
        Repeater {
            model: theme.lite ? 8 : 0
            Rectangle {
                required property int index
                anchors.fill: parent; anchors.margins: -(index + 1) * 2; anchors.topMargin: -(index + 1) * 2 + 4
                radius: sheet.radius + (index + 1) * 2; color: Qt.alpha(theme.text, .016)
            }
        }
        Rectangle { anchors.fill: parent; radius: sheet.radius; color: page.tone.sheet; border.color: page.tone.sheetEdge }
    }
    component Stepper: Rectangle {
        id: stepper
        property int value: 0
        property int low: 0
        property int high: 100
        property string shown: String(now)
        property string what: ""
        property bool compact: false
        property color ground: page.tone.well
        // Its number can be typed as well: a click on it opens the field, and every way out of the field but Escape takes what is there.
        property bool typed: false
        property bool typing: false
        property int given: -1          // typed or pressed just now, until the page has it: shown at once, and − and + go on from there
        property var counts: null       // where not every number can be had: those that can, a press goes to the next of them
        property string about: ""       // what the number belongs to: that of one thing is never shown for another
        readonly property int now: given < 0 ? value : given
        // What the field says as it is typed: null while it is no number.
        readonly property var written: typing ? secondsOf(field.text.trim()) : null
        function secondsOf(said) {      // 90, 90 s, 1:30, 1:02:30, 1 min 30 s as the page writes it; other words are no length: what was there stays
            var one = /^(-?\d+(?:[.,]\d+)?)\s*(?:s|с|秒)?$/i.exec(said), clock = /^(?:(\d+):)?(\d+):([0-5]?\d)$/.exec(said) || /^()(\d+)\s*(?:分|min|мин|хв|dk|mnt)\.?\s*([0-5]?\d)\s*(?:秒|s|с|sn|dtk)\.?$/i.exec(said)
            return one ? Math.round(parseFloat(one[1].replace(",", "."))) : clock ? 3600 * (clock[1] || 0) + 60 * clock[2] + 1 * clock[3] : null
        }
        signal wanted(int value)
        signal brought(string end)      // "low" or "high": what was typed lay beyond it
        // Each press is saved before the page says it back, so quick presses are answered one after the other: the last one counts.
        onValueChanged: if (value === given) given = -1; else if (given >= 0) late.restart()
        onAboutChanged: given = -1
        Timer { id: late; interval: 2500; onTriggered: stepper.given = -1 }      // another number than asked for came, or none
        function press(up) {
            finish(true)
            var next = up ? now + 1 : now - 1
            if (counts) next = counts.reduce(function(found, count) { return up ? (count > now && (found === now || count < found) ? count : found) : (count < now && (found === now || count > found) ? count : found) }, now)
            if (next === now || next < low || next > high) return
            given = next
            late.restart()
            wanted(next)
        }
        function finish(keep) {
            if (!typing) return
            var n = written
            typing = false
            if (!keep || n === null) return
            given = Math.max(low, Math.min(high, n))
            if (given !== n) brought(n > high ? "high" : "low")
            if (given !== value) { late.restart(); wanted(given) }
            else given = -1
        }
        implicitWidth: row.implicitWidth; implicitHeight: compact ? 32 : 36; radius: 18; color: ground
        Row {
            id: row
            RoundKey { implicitWidth: stepper.compact ? 30 : 36; implicitHeight: stepper.height; objectName: stepper.objectName + "Less"; path: "M6 12h12"; enabled: stepper.now > stepper.low; Accessible.name: stepper.what + " −"; onClicked: stepper.press(false) }
            Item {
                height: stepper.height; width: stepper.typing ? Math.max(58, field.implicitWidth + unit.implicitWidth + 26) : Math.max(stepper.compact ? 28 : 40, number.implicitWidth + 8)
                AbstractButton {
                    id: opener
                    objectName: stepper.objectName + "Value"; visible: stepper.typed && !stepper.typing; anchors.fill: parent; hoverEnabled: true
                    background: Rectangle { anchors.fill: parent; anchors.topMargin: 3; anchors.bottomMargin: 3; radius: 10; color: opener.hovered ? page.tone.over : "transparent"; border.width: opener.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    HoverHandler { cursorShape: Qt.IBeamCursor }
                    Accessible.name: stepper.what + " " + stepper.shown; Accessible.description: t("Click to type an exact length", "点击输入精确时长")
                    onClicked: { stepper.given = -1; field.text = stepper.value; stepper.typing = true; field.forceActiveFocus(); field.selectAll() }
                }
                FText { id: number; objectName: stepper.objectName + "Shown"; visible: !stepper.typing; text: stepper.shown; anchors.fill: parent; lineHeight: 1; wrapMode: Text.NoWrap; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                Rectangle {
                    visible: stepper.typing; anchors.fill: parent; anchors.topMargin: 3; anchors.bottomMargin: 3; radius: 10; color: page.tone.sheet; border.width: 2; border.color: theme.accent
                    Row {
                        anchors.centerIn: parent; spacing: 5
                        TextInput {
                            id: field
                            objectName: stepper.objectName + "Field"; anchors.verticalCenter: parent.verticalCenter; maximumLength: 14; selectByMouse: true
                            font.family: backend.fontFamily; font.pixelSize: 15; color: theme.text; selectionColor: Qt.alpha(theme.accent, .35); selectedTextColor: theme.text
                            onAccepted: { stepper.finish(true); opener.forceActiveFocus() }
                            onActiveFocusChanged: if (!activeFocus) stepper.finish(true)
                            Keys.onEscapePressed: function(event) { stepper.finish(false); opener.forceActiveFocus(); event.accepted = true }
                            Accessible.name: stepper.what
                        }
                        FText { id: unit; anchors.baseline: field.baseline; wrapMode: Text.NoWrap; color: page.quietInk; text: t("{n} s", "{n} 秒", {n: ""}).trim() }
                    }
                }
            }
            RoundKey { implicitWidth: stepper.compact ? 30 : 36; implicitHeight: stepper.height; objectName: stepper.objectName + "More"; path: "M12 6v12M6 12h12"; enabled: stepper.now < stepper.high; Accessible.name: stepper.what + " +"; onClicked: stepper.press(true) }
        }
    }
    component Choices: Rectangle {
        id: choices
        property var rows: []           // [{id, text, tip}]
        property bool tight: false
        property var value
        signal wanted(var id)
        implicitWidth: line.implicitWidth + 6; implicitHeight: 36; radius: 18; color: page.tone.well
        Row {
            id: line
            x: 3; y: 3; spacing: 2
            Repeater {
                model: choices.rows.length
                Button {
                    id: key
                    required property int index
                    readonly property var modelData: choices.rows[index] || ({id: "", text: ""})
                    readonly property bool on: modelData.id === choices.value
                    objectName: choices.objectName ? choices.objectName + "_" + modelData.id : ""
                    implicitHeight: 30; leftPadding: page.small || choices.tight ? 7 : 12; rightPadding: leftPadding; hoverEnabled: true
                    background: Rectangle { radius: 15; color: key.on ? page.tone.wellOn : "transparent"; border.width: key.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: FText { text: key.modelData.text; wrapMode: Text.NoWrap; font.pixelSize: page.small ? 12 : 13; verticalAlignment: Text.AlignVCenter; color: key.on || key.hovered ? page.tone.bright : page.quietInk }
                    Accessible.role: Accessible.RadioButton; Accessible.name: modelData.text; Accessible.checked: on
                    Accessible.description: modelData.tip || ""
                    onClicked: choices.wanted(modelData.id)
                    FToolTip { visible: (key.hovered || key.visualFocus) && !!key.modelData.tip && !win.dialogShown; text: key.modelData.tip || "" }
                }
            }
        }
    }

    component LevelKey: Button {
        id: one
        property var shelf: null
        property int at: 0
        property bool folded: false        // the one key that stands for all of them, and opens their list
        readonly property var modelData: page.sets[at] || ({id: "", name: "", own: false, can: false, current: false})
        readonly property bool on: modelData.id !== "" && modelData.id === page.litLevel
        readonly property bool typing: modelData.id !== "" && page.renaming === modelData.id
        readonly property bool first: !folded && at > 0 && modelData.own && !page.sets[at - 1].own && !head.two      // the person's own begin here
        readonly property bool changed: modelData.changed === true
        readonly property bool stopped: modelData.stopped === true
        objectName: "accelSet_" + modelData.id
        readonly property int side: folded ? head.foldSide : head.side
        readonly property int size: folded ? head.foldSize : head.size
        readonly property int mark: folded ? 18 : 0         // the arrow that says there is a list
        TextMetrics { id: whole; font.family: shownName.font.family; font.pixelSize: one.size; font.weight: Font.DemiBold; text: page.nameOfSet(one.modelData) }
        // The ones that come with FreeVideo show their whole name; one of the person's own may be of any length.
        readonly property int edge: first ? 13 : 0
        implicitWidth: (modelData.own ? Math.min(shownName.implicitWidth, 180) : shownName.implicitWidth) + 2 * side + edge + mark; implicitHeight: 36; leftPadding: side + edge; rightPadding: side + mark; hoverEnabled: true
        readonly property bool can: modelData.can      // one that cannot be had says why; it stays under the pointer
        readonly property string reason: can ? "" : page.whyNot(modelData)
        readonly property bool shownHere: on || typing      // brought into sight when it is the one
        onShownHereChanged: if (shownHere && shelf) Qt.callLater(shelf.show, one)
        background: Item {
            Rectangle { visible: one.first; x: 4; width: 1; height: 16; anchors.verticalCenter: parent.verticalCenter; color: page.tone.line }
            Rectangle { anchors.fill: parent; anchors.leftMargin: one.edge; radius: 18; color: one.on ? page.tone.worn : "transparent"; border.width: one.visualFocus ? 2 : 0; border.color: theme.accentHover }
            Rectangle { objectName: "accelChanged_" + one.modelData.id; visible: one.changed; width: 6; height: 6; radius: 3; color: one.on ? page.tone.wornInk : theme.accent
                x: parent.width - one.mark - width - 5; y: 7 }       // in the corner, where it takes no room: no other level moves
            AccelGlyph { visible: one.mark > 0; x: parent.width - one.side - width + 3; anchors.verticalCenter: parent.verticalCenter; size: 14; path: "M6 9l6 6 6-6"; ink: page.tone.wornInk }
        }
        contentItem: FText {
            id: shownName
            text: one.typing ? typed.text : whole.text; wrapMode: Text.NoWrap; elide: Text.ElideRight; verticalAlignment: Text.AlignVCenter
            opacity: one.typing ? 0 : 1; font.pixelSize: one.size; font.weight: one.on || one.typing ? Font.DemiBold : Font.Normal
            color: one.on ? Qt.alpha(page.tone.wornInk, one.stopped ? .5 : 1) : !one.can || one.stopped ? page.faintInk : one.hovered ? page.tone.bright : page.quietInk
        }
        Accessible.role: folded ? Accessible.ComboBox : Accessible.RadioButton; Accessible.checked: on; Accessible.name: page.nameOfSet(modelData) + (changed ? t(", changed", "，已改动") : ""); Accessible.description: reason || (stopped ? page.stoppedWords : "")
        onClicked: if (folded) levels.opened ? levels.close() : levels.show(visualFocus); else if (can) page.wear(modelData.id)
        onDoubleClicked: if (modelData.own && !folded) page.renaming = modelData.id
        Keys.onPressed: function(event) { if (event.key === Qt.Key_F2 && one.modelData.own) { page.renaming = one.modelData.id; event.accepted = true } }
        FToolTip { visible: (one.hovered || one.visualFocus && !one.can) && !win.dialogShown && !levels.opened && text !== ""; text: one.reason || (shownName.truncated ? page.nameOfSet(one.modelData) : "") }
        TextInput {
            id: typed
            objectName: "accelTyped"
            anchors.fill: parent; anchors.leftMargin: one.side + one.edge; anchors.rightMargin: 10 + one.mark; verticalAlignment: TextInput.AlignVCenter; clip: true
            visible: one.typing; maximumLength: 40; selectByMouse: true; font.family: backend.fontFamily; font.pixelSize: one.size; font.weight: Font.DemiBold
            color: one.on ? page.tone.wornInk : page.tone.bright; selectionColor: one.on ? theme.bg : theme.accent; selectedTextColor: one.on ? theme.text : page.tone.wornInk
            function begin() {
                var typedBefore = early.text, done = early.done; early.done = false
                text = typedBefore || one.modelData.name; forceActiveFocus()
                if (typedBefore) cursorPosition = text.length; else selectAll()
                if (done && one.folded) Qt.callLater(finish, true)      // which level the key has is just being worked out
                else if (done) finish(true)
            }
            onVisibleChanged: if (visible) begin()
            Component.onCompleted: if (visible) begin()
            function finish(keep) { var row = one.modelData; if (page.renaming !== row.id) return; page.renaming = ""; if (keep && text.trim() !== row.name) accel.rename(row.id, text) }
            onAccepted: finish(true)
            onActiveFocusChanged: if (!activeFocus) finish(true)
            Keys.onEscapePressed: finish(false)
            Accessible.name: t("Name of this level", "这一档的名字")
        }
    }

    // A row of levels: it is moved sideways where they do not fit.
    component Shelf: Flickable {
        id: run
        property int from: 0
        property int count: 0
        property int gap: 4
        contentWidth: strip.implicitWidth + 6; implicitWidth: contentWidth; height: 42; clip: true
        boundsBehavior: Flickable.StopAtBounds; interactive: contentWidth > width
        function show(item) { if (!item || width <= 0) return; var from = item.x + strip.x - 28, to = from + item.width + 56; contentX = Math.max(0, Math.min(contentWidth - width, from < contentX ? from : to > contentX + width ? to - width : contentX)) }
        WheelHandler { acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad; enabled: run.interactive
            onWheel: function(event) { var by = event.angleDelta.y || event.angleDelta.x; run.contentX = Math.max(0, Math.min(run.contentWidth - run.width, run.contentX - by / 2)) } }
        Fade { parent: run; anchors.left: parent.left; visible: run.contentX > 1; from: page.ground; to: Qt.alpha(page.ground, 0) }
        Fade { parent: run; anchors.right: parent.right; visible: run.contentX < run.contentWidth - run.width - 1; from: Qt.alpha(page.ground, 0); to: page.ground }
        Row {
            id: strip
            x: 3; y: 3; spacing: run.gap
            Repeater { model: run.count; LevelKey { required property int index; at: run.from + index; shelf: run } }
        }
    }

    // The sets, and undo and more.
    RowLayout {
        id: head
        visible: !wait.visible || !wait.speaks
        anchors.left: parent.left; anchors.leftMargin: page.small ? 20 : 36; anchors.right: wardrobe.left; anchors.rightMargin: packed ? 4 : folded ? 8 : 20
        anchors.top: parent.top; anchors.topMargin: 24; spacing: folded || packed ? 0 : 4; height: 36
        // The names stand closer first, "Restore default" is its mark, and then the person's own levels have a row of their own.
        FontMetrics { id: nameFont; font.family: backend.fontFamily; font.pixelSize: 15; font.weight: Font.DemiBold }
        function wide(rows) { return rows.reduce(function(sum, row) { var one = nameFont.advanceWidth(page.nameOfSet(row)); return sum + 4 + (row.own ? Math.min(180, one) + 3 : one) }, 6) }
        readonly property var ours: page.sets.filter(function(row) { return !row.own })
        readonly property real room: width - (page.small ? 2 * 36 + 3 * spacing : 4 * 36 + 5 * spacing)      // beside the keys, "Restore default" as its mark
        // In a small window the five names stand there whole, or one key has the present one and opens the list of all: none is
        // ever cut. Before the row is folded the names stand closest, and the two keys beside them are narrower: saving a new one is
        // in sight in every width.
        FontMetrics { id: lowFont; font.family: backend.fontFamily; font.pixelSize: 13; font.weight: Font.DemiBold }
        readonly property real least: page.small && page.side > 0 ? ours.reduce(function(sum, row) { return sum + Math.ceil(lowFont.advanceWidth(page.nameOfSet(row))) }, 6) : 0       // from the width of the page alone, as the row's own depends on the answer
        // The key of the plugins' sets is one more name, with an arrow, and with a line before it where none of the person's own stands there.
        readonly property string plugins: page.brought.length ? t("Plugins", "插件") : ""
        readonly property int pluginKey: plugins ? 1 : 0
        readonly property int arrow: 18
        readonly property int beside: pluginKey * (arrow + 4 + 13)
        readonly property bool close: least > 6 && least + 20 * ours.length - 4 + (pluginKey ? Math.ceil(lowFont.advanceWidth(plugins)) + beside + 16 : 0) > page.side - 81
        // How wide the names are at their closest, whichever of them is the present one, and what is left beside them with both keys at their narrowest.
        FontMetrics { id: lowPlain; font.family: backend.fontFamily; font.pixelSize: 13 }
        readonly property real closest: ours.reduce(function(sum, row) { return sum + lowPlain.advanceWidth(page.nameOfSet(row)) }, 4 + 14 * ours.length)
                                        + ours.reduce(function(most, row) { var name = page.nameOfSet(row); return Math.max(most, lowFont.advanceWidth(name) - lowPlain.advanceWidth(name)) }, 0)
                                        + (pluginKey ? lowPlain.advanceWidth(plugins) + beside + 12 : 0)
        readonly property real spare: page.side - 33 - closest
        readonly property bool folded: close && spare < -1
        readonly property bool packed: close && !folded
        readonly property int keySide: packed ? Math.min(36, 26 + Math.floor(Math.max(0, spare) / 2)) : 36
        readonly property real foldRoom: page.side + 12 - 2 * 36 - (pluginKey ? lowFont.advanceWidth(plugins) + arrow + 2 * 11 + 13 : 0)
        readonly property int foldSize: ours.reduce(function(most, row) { return Math.max(most, nameFont.advanceWidth(page.nameOfSet(row))) }, 0) + 28 + 18 <= foldRoom ? 15 : 13
        readonly property int foldSide: foldSize === 15 ? 14 : 11
        readonly property bool two: !folded && ours.length < page.sets.length && (packed || wide(page.sets) + 13 + plug + 16 * (page.sets.length + pluginKey) > room)
        readonly property int shown: two ? ours.length : page.sets.length
        readonly property real plug: pluginKey ? nameFont.advanceWidth(plugins) + beside : 0
        readonly property real names: wide(two ? ours : page.sets) + (shown > ours.length ? 13 : 0) + plug
        readonly property bool worded: !page.small && names + 24 * (shown + pluginKey) + reset.implicitWidth - 36 <= room
        readonly property int size: packed || page.small && names + 16 * (shown + pluginKey) > room ? 13 : 15          // the smallest window, long names
        readonly property int side: packed ? 6 : names + 32 * (shown + pluginKey) + (page.small ? 0 : reset.implicitWidth - 36) <= room ? 16 : names + 24 * (shown + pluginKey) > room ? 8 : 12
        LevelKey {
            id: present
            objectName: "accelLevel"; folded: true; visible: head.folded; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: wanted; Layout.maximumWidth: wanted
            Layout.topMargin: 3; Layout.bottomMargin: 3          // as high as the row of names, so nothing moves up or down where one becomes the other
            readonly property real wanted: typing ? head.foldRoom : Math.min(Math.ceil(implicitWidth), head.foldRoom)
            at: { var id = page.renaming || page.levelId; for (var i = 0; i < page.sets.length; i++) if (page.sets[i].id === id) return i; return 0 }
        }
        Shelf { id: shelf; objectName: "accelShelf"; visible: !head.folded; Layout.fillWidth: true; Layout.preferredWidth: contentWidth; Layout.maximumWidth: contentWidth; Layout.preferredHeight: 42; Layout.leftMargin: -3; count: head.folded ? 0 : head.shown; gap: head.packed ? 2 : 4 }
        Button {
            id: plugs
            objectName: "accelPlugins"
            visible: head.pluginKey > 0
            readonly property int side: head.folded ? 11 : head.side
            readonly property int size: head.folded ? 13 : head.size
            readonly property int edge: head.folded || head.shown > head.ours.length ? 0 : 13
            implicitWidth: plugsName.implicitWidth + 2 * side + edge + head.arrow; implicitHeight: 36; leftPadding: side + edge; rightPadding: side + head.arrow; hoverEnabled: true
            background: Item {
                Rectangle { visible: plugs.edge > 0; x: 4; width: 1; height: 16; anchors.verticalCenter: parent.verticalCenter; color: page.tone.line }
                Rectangle { anchors.fill: parent; anchors.leftMargin: plugs.edge; radius: 18; color: broughtList.visible ? page.tone.over : "transparent"; border.width: plugs.visualFocus ? 2 : 0; border.color: theme.accentHover }
                AccelGlyph { x: parent.width - plugs.side - width + 3; anchors.verticalCenter: parent.verticalCenter; size: 14; path: "M6 9l6 6 6-6"; ink: plugsName.color }
            }
            contentItem: FText { id: plugsName; text: head.plugins; wrapMode: Text.NoWrap; verticalAlignment: Text.AlignVCenter; font.pixelSize: plugs.size; font.weight: broughtList.visible ? Font.DemiBold : Font.Normal; color: plugs.hovered || broughtList.visible ? page.tone.bright : page.quietInk }
            Accessible.role: Accessible.ButtonMenu; Accessible.name: head.plugins
            onClicked: broughtList.opened ? broughtList.close() : broughtList.open()
        }
        // Beside the names, and in sight however many there are.
        RoundKey { objectName: "accelSaveNew"; visible: page.levelId !== ""; implicitWidth: head.keySide; path: "M12 5v14M5 12h14"; mark: 16; tip: t("Save as a new level", "另存为一档"); onClicked: page.saveNew() }
        Item { Layout.fillWidth: true; Layout.preferredWidth: 0 }
        Button {
            id: reset
            objectName: "accelRestore"
            visible: head.worded && !!page.level && page.level.changed === true
            text: t("Restore default", "恢复默认"); implicitHeight: 36; leftPadding: 10; rightPadding: 10; hoverEnabled: true
            background: Rectangle { radius: 18; color: reset.hovered ? page.tone.over : "transparent"; border.width: reset.visualFocus ? 2 : 0; border.color: theme.accentHover }
            contentItem: FText { text: reset.text; wrapMode: Text.NoWrap; font.pixelSize: 13; verticalAlignment: Text.AlignVCenter; color: reset.hovered ? page.tone.bright : page.quietInk }
            onClicked: page.restoreLevel()
        }
        RoundKey { objectName: "accelRestoreMark"; visible: !page.small && !head.worded && !!page.level && page.level.changed === true; path: page.restoreMark; tip: reset.text; onClicked: page.restoreLevel() }
        RoundKey { objectName: "accelUndo"; visible: !page.small; path: "M8 5 4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-3"; tip: t("Undo", "撤销"); enabled: page.ready && page.view.can_undo; onClicked: page.undo() }
        RoundKey { id: more; objectName: "accelMore"; held: menu.visible; implicitWidth: head.keySide; path: "M5 12h.01M12 12h.01M19 12h.01"; tip: menu.opened ? "" : t("More", "更多"); Accessible.name: t("More", "更多"); onClicked: menu.opened ? menu.close() : menu.open() }
    }

    readonly property string restoreMark: "M4 12a8 8 0 1 0 2.5-5.8M4 4v5h5"
    Shelf { id: ownShelf; objectName: "accelOwnShelf"; visible: head.two; anchors.left: head.left; anchors.leftMargin: -3; anchors.top: head.bottom; anchors.topMargin: 1; width: Math.min(contentWidth, head.width + 3); from: head.shown; count: page.sets.length - head.shown }
    // A level that failed twice in a row: said right under the names, one of which it is about.
    Row {
        id: halted
        visible: page.ready && !!page.level && page.level.stopped === true
        anchors.left: head.left; anchors.leftMargin: 12; anchors.top: head.two ? ownShelf.bottom : head.bottom; anchors.topMargin: head.two ? 12 : 16; spacing: 10       // the row of one's own ends 3 under its names
        FText { id: haltedWords; objectName: "accelStopped"; text: page.stoppedWords; width: Math.min(implicitWidth, head.width - 12 - onAgain.implicitWidth - 10); font.pixelSize: 13; color: page.quietInk; Accessible.role: Accessible.AlertMessage; Accessible.name: text }
        Button {
            id: onAgain
            objectName: "accelAgain"; anchors.baseline: haltedWords.baseline; padding: 0; implicitHeight: onAgainWord.implicitHeight; hoverEnabled: true
            background: Rectangle { color: "transparent"; radius: 4; border.width: onAgain.visualFocus ? 2 : 0; border.color: theme.accentHover }
            contentItem: FText { id: onAgainWord; text: t("Turn on again", "重新启用"); wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: onAgain.hovered ? theme.accentHover : theme.accent }
            onClicked: accel.again(page.levelId)
        }
    }

    component ToastKey: FText {
        signal pressed()
        wrapMode: Text.NoWrap; color: theme.accent; font.weight: Font.DemiBold
        MouseArea { anchors.fill: parent; anchors.margins: -8; cursorShape: Qt.PointingHandCursor; onClicked: { toast.opacity = 0; parent.pressed() } }
    }
    component Row1: Button {
        id: entry
        property string path: ""
        implicitHeight: 40; leftPadding: 14; rightPadding: 14; hoverEnabled: true; width: parent ? parent.width : implicitWidth
        background: Rectangle { radius: 12; color: entry.hovered || entry.visualFocus ? page.tone.entryOver : "transparent" }
        contentItem: Row { spacing: 12
            AccelGlyph { beside: entryWords; y: entryWords.y + line; path: entry.path; ink: page.quietInk }
            FText { id: entryWords; text: entry.text; wrapMode: Text.NoWrap; anchors.verticalCenter: parent.verticalCenter } }
        Accessible.role: Accessible.MenuItem
    }
    readonly property var own: { for (var i = 0; i < sets.length; i++) if (sets[i].own && sets[i].id === levelId) return sets[i]; return null }
    Popup {
        id: menu
        objectName: "accelMenu"
        parent: more; x: Math.max(more.width - width, edge); y: more.height + 6; padding: 6; focus: true
        property real edge: -9999                // it stays on the page: a long line does not reach over the panes at the left
        onAboutToShow: edge = 12 - more.mapToItem(page, 0, 0).x
        // The lines are as wide as the menu, so its width is worked out from what each of them needs.
        width: 12 + Math.max(180, share.implicitWidth, tooRow.visible ? tooRow.implicitWidth : 0, paste.implicitWidth, undoRow.visible ? undoRow.implicitWidth : 0, restoreRow.visible ? restoreRow.implicitWidth : 0, name.visible ? Math.max(name.implicitWidth, bare.implicitWidth) : 0, whose.visible ? whose.implicitWidth : 0)
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        background: Sheet { }
        contentItem: Column {
            Row1 { id: undoRow; objectName: "accelUndoRow"; visible: page.small; enabled: page.ready && page.view.can_undo; opacity: enabled ? 1 : .4; path: "M8 5 4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-3"; text: t("Undo", "撤销"); onClicked: { menu.close(); page.undo() } }
            Row1 { id: restoreRow; objectName: "accelRestoreRow"; visible: page.small && !!page.level && page.level.changed === true; path: page.restoreMark; text: t("Restore default", "恢复默认"); onClicked: { menu.close(); page.restoreLevel() } }
            Row1 { id: tooRow; objectName: "accelOthersRow"; visible: page.ready && !!page.view.differs && page.view.differs.indexOf(page.tab) >= 0; path: "M12 4 4 8.2l8 4.2 8-4.2zM4 12.2l8 4.2 8-4.2M4 16.2l8 4.2 8-4.2"; text: t("Use this \"{kind}\" setting for the other levels", "把“{kind}”用到其他档", {kind: page.kindWords[page.tab] || ""}); onClicked: { menu.close(); accel.others(page.tab) } }
            Row1 { id: share; objectName: "accelShare"; path: "M12 15V4m-4 4 4-4 4 4M5 13v6h14v-6"; text: t("Share this level", "分享这一档"); onClicked: { menu.close(); accel.makeCode(page.own ? page.own.id : "", true) } }
            Row1 { id: bare; objectName: "accelShareBare"; visible: !!page.own; path: share.path; text: t("Share without the name", "分享，不带名字"); onClicked: { menu.close(); accel.makeCode(page.own.id, false) } }
            Row1 { id: paste; objectName: "accelPaste"; path: "M9 4h6v3H9zM9 5.5H6V20h12V5.5h-3M9 12h6M9 16h4"; text: t("Paste a share code", "粘贴分享码"); onClicked: { menu.close(); pasting.open() } }
            Row1 { id: name; visible: !!page.own; path: "M4 20h4L19 9l-4-4L4 16z"; text: t("Rename", "改名"); onClicked: { menu.close(); page.renaming = page.own.id } }
            Row1 { visible: !!page.own; path: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"; text: t("Delete", "删除"); onClicked: { menu.close(); accel.remove(page.own.id); toast.say(t("Deleted", "已删除"), false, true) } }
            Row1 { id: whose; objectName: "accelMakers"; visible: page.makers.length > 0; path: "M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M14.7 9.5a3.7 3.7 0 1 0 0 5"; text: t("Authors and licenses", "作者和许可证"); onClicked: { menu.close(); page.makersAsked("") } }
        }
    }

    Popup {
        id: broughtList
        objectName: "accelBroughtList"
        parent: plugs; x: plugs.edge; y: plugs.height + 6; padding: 6; focus: true; width: Math.min(280, page.width - 24)
        onAboutToShow: x = Math.min(plugs.edge, page.width - 12 - width - plugs.mapToItem(page, 0, 0).x)        // the whole of it is in the window
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        background: Sheet { }
        readonly property int most: 6           // in sight before it is scrolled, with half of the next
        function headed(at) { return at === 0 || page.brought[at].plugin !== page.brought[at - 1].plugin }
        function go(to) { var next = broughtRows.itemAt(to); if (next) next.key.forceActiveFocus(Qt.TabFocusReason) }
        onOpened: { var first = broughtRows.itemAt(0); if (first) first.key.forceActiveFocus(Qt.PopupFocusReason) }
        contentItem: Flickable {
            id: broughtRoom
            readonly property var next: broughtRows.count > broughtList.most ? broughtRows.itemAt(broughtList.most) : null
            implicitHeight: Math.min(contentHeight, next ? next.y + next.key.y + 28 : contentHeight, page.height - head.y - head.height - 6 - 12 - 12)
            contentHeight: broughtLines.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
            ScrollBar.vertical: FScrollBar { }
            Column {
                id: broughtLines
                width: parent.width
                Repeater {
                    id: broughtRows
                    model: page.brought
                    Column {
                        id: one
                        required property int index
                        required property var modelData
                        readonly property alias key: oneKey
                        readonly property bool headed: broughtList.headed(index)
                        readonly property string about: page.saidIn(modelData.note) || ""
                        width: broughtLines.width
                        Item { visible: one.headed && one.index > 0; width: 1; height: 6 }
                        Rectangle { visible: one.headed && one.index > 0; width: parent.width; height: 1; color: page.tone.line }
                        FText { objectName: "accelBroughtBy_" + one.index; visible: one.headed; height: 32; leftPadding: 14; rightPadding: 14; width: parent.width; verticalAlignment: Text.AlignVCenter; wrapMode: Text.NoWrap; elide: Text.ElideRight; font.pixelSize: 12; color: page.quietInk
                            text: (page.saidIn(one.modelData.i18n, true) || {}).name || one.modelData.name }
                        Button {
                            id: oneKey
                            objectName: "accelBrought_" + one.index
                            width: parent.width; implicitHeight: 56; leftPadding: 14; rightPadding: 14; topPadding: 0; bottomPadding: 0; hoverEnabled: true
                            text: page.saidIn(one.modelData.label) || ""
                            background: Rectangle { radius: 10; color: oneKey.hovered || oneKey.visualFocus ? page.tone.entryOver : "transparent" }
                            contentItem: Item { Column { spacing: 1; width: parent.width; anchors.verticalCenter: parent.verticalCenter
                                FText { text: oneKey.text; width: parent.width; wrapMode: Text.NoWrap; elide: Text.ElideRight }
                                FText { visible: text !== ""; text: one.about; width: parent.width; wrapMode: Text.NoWrap; elide: Text.ElideRight; font.pixelSize: 12; color: page.quietInk } } }
                            Accessible.role: Accessible.MenuItem; Accessible.name: text; Accessible.description: one.about
                            Keys.onDownPressed: broughtList.go(one.index + 1)
                            Keys.onUpPressed: broughtList.go(one.index - 1)
                            onActiveFocusChanged: if (activeFocus && broughtRoom.height > 0) broughtRoom.contentY = Math.max(0, Math.min(Math.max(broughtRoom.contentY, one.y + y + height - broughtRoom.height), one.y))      // its plugin's name too
                            onClicked: { broughtList.close(); page.chooseSet(one.modelData, text) }
                        }
                    }
                }
            }
        }
    }

    // All levels, where one key stands for them.
    Popup {
        id: levels
        objectName: "accelLevels"
        parent: present; y: present.height + 6; padding: 6; focus: true
        width: Math.min(12 + Math.max(180, page.sets.reduce(function(most, row) { return Math.max(most, Math.ceil(nameFont.advanceWidth(page.nameOfSet(row))) + 28 + 30 + 14) }, 0)), page.width - 40)
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        background: Sheet { }
        property bool byKeys: false              // opened from the keyboard, which goes back to the key afterwards
        function show(keys) { byKeys = keys; open() }
        onOpened: { var row = levelRows.itemAt(present.at); if (row) row.forceActiveFocus(byKeys ? Qt.TabFocusReason : Qt.PopupFocusReason) }
        onClosed: if (byKeys && !page.renaming) present.forceActiveFocus(Qt.TabFocusReason)
        contentItem: Flickable {
            id: levelList
            implicitHeight: Math.min(contentHeight, page.height - head.y - head.height - 6 - 12 - 12); contentHeight: levelLines.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
            ScrollBar.vertical: FScrollBar { }
            Column {
                id: levelLines
                width: levelList.width
                Repeater {
                    id: levelRows
                    model: page.sets.length
                    Row1 {
                        id: line
                        required property int index
                        readonly property var row: page.sets[index] || ({id: "", name: "", own: false, can: false})
                        readonly property bool on: row.id === page.litLevel
                        readonly property bool faint: !row.can || row.stopped === true
                        objectName: "accelLevel_" + row.id
                        contentItem: Item {
                            AccelGlyph { visible: line.on; anchors.verticalCenter: parent.verticalCenter; path: "M5 12.5l4.5 4.5L19 7.5"; ink: theme.accent }
                            FText { id: lineName; x: 30; width: Math.min(implicitWidth, parent.width - x - (line.row.changed ? 14 : 0)); anchors.verticalCenter: parent.verticalCenter; wrapMode: Text.NoWrap; elide: Text.ElideRight
                                text: page.nameOfSet(line.row); color: line.faint ? page.faintInk : theme.text; font.weight: line.on ? Font.DemiBold : Font.Normal }
                            Rectangle { visible: line.row.changed === true; x: lineName.x + lineName.width + 8; anchors.verticalCenter: parent.verticalCenter; width: 6; height: 6; radius: 3; color: theme.accent }
                        }
                        Accessible.role: Accessible.RadioButton; Accessible.checked: on; Accessible.name: page.nameOfSet(row) + (row.changed ? t(", changed", "，已改动") : ""); Accessible.description: tip
                        readonly property string tip: !row.can ? page.whyNot(row) : row.stopped === true ? page.stoppedWords : ""
                        FToolTip { visible: line.tip !== "" && (line.hovered || line.visualFocus) && !win.dialogShown; text: line.tip }
                        function choose() { if (!row.can) return; levels.close(); if (!on) page.wear(row.id) }
                        onClicked: choose()
                        Keys.onReturnPressed: choose()
                        Keys.onEnterPressed: choose()
                        function go(to) { var next = levelRows.itemAt(to); if (next) next.forceActiveFocus(Qt.TabFocusReason) }
                        Keys.onUpPressed: go(index - 1)
                        Keys.onDownPressed: go(index + 1)
                        onActiveFocusChanged: if (activeFocus) levelList.contentY = Math.max(0, Math.min(Math.max(levelList.contentY, y + height - levelList.height), y))
                    }
                }
            }
        }
    }

    AccelWait {
        id: wait
        anchors.fill: parent; visible: page.installed && !page.ready
        absent: page.view.failure === "NoInstallation"; failure: page.view.failure && !absent ? page.view.failure : ""; at: page.view.at || ""
        onAgain: accel.reopen()
    }

    AccelStage {
        id: stage
        objectName: "accelStage"
        anchors.left: parent.left; anchors.leftMargin: page.small ? 12 : 36; anchors.right: wardrobe.left
        anchors.top: head.bottom; anchors.bottom: foot.top
        below: hint.visible && hint.height > 36 ? hint.height + 26 : hint.room        // in two lines it reaches under the lowest block
        above: halted.visible ? halted.y + halted.height - y + 12 : ownShelf.visible ? ownShelf.y + ownShelf.height - y + 9 : 0
        layers: page.tower; names: page.small ? page.titles : []; at: page.foretold && page.wished ? page.wished : page.at; small: page.small; narrow: page.narrow; calm: page.calm; tone: page.tone
        onPicked: function(key) { page.pick(key) }
        onRemoveAsked: function(key) { page.takeOff(key) }
    }
    // Said once: until it is closed, or something was changed. That saved levels could not be read is said first, and until it is closed.
    Rectangle {
        id: hint
        objectName: "accelHint"
        // Gone with the first change, it leaves its room: the pyramid does not move then. Closed by its key, or in another window size, it gives it back.
        property real room: 0
        property bool closed: false
        onVisibleChanged: room = !visible && !closed && page.visible && height > 36 ? height + 26 : 0
        Connections { target: page; function onWidthChanged() { hint.room = 0 } }
        readonly property bool lost: page.ready && page.view.unread_levels === true
        visible: page.ready && (lost || !page.narrow && page.view.hint === true && page.view.state !== "cannot_run")
        anchors.left: parent.left; anchors.leftMargin: page.small ? 20 : 36; anchors.bottom: foot.top; anchors.bottomMargin: 14
        width: Math.min(told.implicitWidth, wardrobe.x - x - 12); height: Math.max(36, told.implicitHeight); radius: Math.min(18, height / 2); color: page.tone.key
        // The notice stands in the same place: one of the two at a time. It keeps its room, so nothing moves.
        opacity: toast.visible ? 0 : 1; enabled: !toast.visible
        Row {
            id: told
            leftPadding: page.small ? 12 : 14; rightPadding: page.small ? 0 : 4; spacing: page.small ? 6 : 10
            AccelGlyph { id: hand; beside: hintWords; y: hintWords.y + line; path: hint.lost ? "M12 8h.01M12 11.5v4.5M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18" : "M9 11V5.5a1.5 1.5 0 0 1 3 0V11m0-1a1.5 1.5 0 0 1 3 0v1.5a1.5 1.5 0 0 1 3 0V16a5 5 0 0 1-5 5h-1.5a5 5 0 0 1-4-2L5 15.5a1.4 1.4 0 0 1 2.2-1.7L9 15.5z"; ink: page.quietInk }
            FText { id: hintWords; objectName: "accelHintWords"; width: Math.min(implicitWidth, wardrobe.x - hint.x - 12 - (page.small ? 78 : 92)); anchors.verticalCenter: parent.verticalCenter; topPadding: 6 + lift; bottomPadding: 6 - lift; font.pixelSize: 13; color: page.quietInk
                text: hint.lost ? t("Your saved quality levels could not be read, so the defaults are in use. The old file is kept.", "未能读取保存的质量档位，已恢复默认。原文件已保留。") : t("Click a layer and change it on the right, or just drag", "点一层，在右边换；也可以直接拖") }
            RoundKey { objectName: "accelHintClose"; mark: 14; path: "M7 7l10 10M17 7 7 17"; tip: t("Close", "关闭"); anchors.verticalCenter: parent.verticalCenter; anchors.verticalCenterOffset: hintWords.lineCount > 1 ? 0 : hand.y + (hand.height - parent.height) / 2; onClicked: { hint.closed = true; hint.lost ? accel.lostTold() : accel.hinted() } }
        }
    }

    // What there is to know of the steps that are on. It stands here, where it takes no room from the list and moves nothing.
    Column {
        id: aside
        objectName: "accelAside"
        readonly property var steps: { for (var i = 0; i < page.tower.length; i++) if (page.tower[i].kind === "sampler") return page.tower[i]; return null }
        // The names come before the rest: what is said of a piece is in its row of the list too.
        readonly property var row: { var id = steps ? steps.id : ""; return (page.lists.sampler || []).filter(function(one) { return one.id === id })[0] || null }
        visible: page.ready && !hint.visible && page.tab === "sampler" && !!steps; spacing: 2
        anchors.left: parent.left; anchors.leftMargin: page.small ? 20 : 36; anchors.bottom: foot.top; anchors.bottomMargin: 14
        width: wardrobe.x - x - 12
        FText { objectName: "accelUnfit"; visible: !!aside.steps && (aside.row ? aside.row.references : aside.steps.references) === false; width: parent.width; font.pixelSize: 13; color: page.quietInk; text: t("With reference media, the default acceleration is recommended", "带参考素材时推荐用默认方案") }
        FText {
            readonly property string itself: aside.row ? page.sayOf(aside.row) : ""
            readonly property string onlyOne: !page.foretold && !!aside.steps && page.barred(aside.steps) ? page.secondWords : ""
            objectName: onlyOne ? "accelNoSecond" : "accelStepsSay"; visible: text !== ""; width: parent.width; font.pixelSize: 13; color: page.quietInk; text: [itself, onlyOne].filter(Boolean).join(" · ")
        }
    }

    // ---- the wardrobe ------------------------------------------------------------------------------------------
    Rectangle {
        id: wardrobe
        objectName: "accelWardrobe"
        width: page.cupboard; radius: 20; color: theme.surface; border.color: theme.border; visible: page.ready
        anchors.right: parent.right; anchors.rightMargin: 20; anchors.top: parent.top; anchors.topMargin: 20
        height: foot.y - 20         // as high as the page allows: what stands at its foot does not move from one kind to another
        // What belongs to the chosen piece, and the field for a link, stay in sight under a long list, which keeps the height of two of its rows, in a small window of three where the kinds take one line. The counts of a piece are never cut: the list gives them up to half a row more.
        readonly property real free: height - tabs.height - 28
        readonly property bool low: page.small && height < 400       // the lowest window: lines stand closer
        readonly property real under: fold ? fold.under : Math.min(below.implicitHeight, Math.max(100, free - 8 - Math.min(inside.implicitHeight, Math.max(page.tab === "sampler" ? 72 : 122, Math.min(page.small && tabRow.oneLine ? 154 : 122, free - 8 - below.implicitHeight)))))
        readonly property bool joined: !!fold && fold.joined
        // Beside the narrowest pyramid nothing stands half cut at rest: the list has the height of whole rows, and what belongs to the
        // chosen piece is there whole. Of that the key for a link gives way first, one scroll below it; where all of it would leave no
        // row, it goes on under the last row and scrolls with the list. So it does as well where a list of makers would show fewer than
        // two rows and a half of more: nobody would know of the others.
        readonly property var fold: {
            if (!page.narrow || linkBox.open) return null
            var count = cards.makers.length + (others.all.length ? 1 : 0) + others.makers.length, own = boxed.filled ? boxed.implicitHeight : below.implicitHeight, all = below.implicitHeight
            function fits(under, last) {
                var room = under > 0 ? free - 8 - under : free
                if (54 * count - 8 <= room) return {under: under, high: 46, list: room, joined: false, some: true}
                var n = Math.max(1, Math.round((room + 8) / 54))
                if ((room + 8) / n < 48 && n > 1) n--
                var high = Math.min(Math.floor((room + 8) / n - 8), last ? 60 : 999)
                return high < 40 || high > 60 ? null : {under: under, high: high, list: n * (high + 8) - 8, joined: false, some: n > 2 || count <= (page.tab === "sampler" ? n : 2 * n)}
            }
            var both = fits(all, own >= all), one = fits(own, true)
            return both && both.some ? both : one && one.some ? one : Object.assign(fits(0, true) || {under: 0, high: 46, list: free}, {joined: true})
        }
        Rectangle {
            id: tabs
            x: 10; y: 10; width: parent.width - 20; height: tabRow.implicitHeight + 6; radius: 14; color: page.tone.tabs
            Flow {
                id: tabRow
                x: 3; y: 3; width: parent.width - 6
                // A long word gets more of the line than a short one.
                readonly property var wide: page.tabKinds.map(function(kind) { return Math.ceil(tabFont.advanceWidth(page.kindWords[kind.id] || "")) })
                readonly property int needed: wide.reduce(function(sum, one) { return sum + one }, 0)
                readonly property bool oneLine: needed + 6 * wide.length <= width
                readonly property int spare: Math.max(0, Math.floor((width - needed) / Math.max(1, wide.length)))
                Repeater {
                    id: tabKeys
                    model: page.tabKinds.length
                    Button {
                        id: tabKey
                        required property int index
                        readonly property var modelData: page.tabKinds[index] || ({id: ""})
                        readonly property bool on: modelData.id === page.tab
                        objectName: "accelTab_" + modelData.id
                        implicitHeight: 38; padding: 0; hoverEnabled: true
                        width: tabRow.oneLine ? (tabRow.wide[index] || 0) + tabRow.spare : Math.floor(tabRow.width / 3)
                        background: Rectangle { radius: 11; color: tabKey.on ? page.tone.tabOn : "transparent"; border.width: tabKey.visualFocus ? 2 : 0; border.color: theme.accentHover }
                        contentItem: FText { text: page.kindWords[tabKey.modelData.id] || ""; wrapMode: Text.NoWrap; elide: Text.ElideRight; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                            font.pixelSize: 14; font.weight: tabKey.on ? Font.DemiBold : Font.Normal; color: tabKey.on || tabKey.hovered ? page.tone.bright : page.quietInk }
                        Accessible.role: Accessible.PageTab; Accessible.name: page.kindWords[modelData.id] || ""; Accessible.checked: on
                        onClicked: page.choose(modelData.id)
                        function go(by) { var next = page.tabKinds[index + by]; if (next) { tabKeys.itemAt(index + by).forceActiveFocus(); page.choose(next.id) } }
                        Keys.onLeftPressed: go(-1)
                        Keys.onRightPressed: go(1)
                    }
                }
            }
            FontMetrics { id: tabFont; font.family: backend.fontFamily; font.pixelSize: 14; font.weight: Font.DemiBold }
        }
        Flickable {
            id: scroll
            objectName: "accelStepsList"
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: tabs.bottom
            anchors.margins: 10; anchors.topMargin: 8; height: wardrobe.fold ? wardrobe.fold.list : wardrobe.free - wardrobe.under - 8; clip: true; contentHeight: wardrobe.joined ? tail.y + below.implicitHeight : inside.implicitHeight; boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
            ScrollBar.vertical: FScrollBar { }
            onMovementEnded: snap()
            onContentYChanged: page.rolled = true
            HoverHandler { onPointChanged: { var at = point.scenePosition; if (at.x !== page.pointed.x || at.y !== page.pointed.y) { page.pointed = at; page.rolled = false } } }
            function snap() {       // to whole rows, where one can be cut
                var step = page.cardHigh + 8, at = Math.round(contentY / step) * step
                if (wardrobe.fold && contentY <= Math.max(0, inside.implicitHeight - height)) contentY = at
            }
            Column {
                id: inside
                width: scroll.width; spacing: 8      // no room is made for the bar only when it scrolls: other widths wrap other words, and it would never settle
                Repeater {
                    id: cards
                    readonly property var rows: page.rowsOf(page.tab)
                    readonly property var folded: page.foldOf(page.makersOf(rows))
                    readonly property var makers: folded.first
                    model: makers.length
                    AccelCard {
                        required property int index
                        rows: cards.makers[index] || []; host: page; width: inside.width
                    }
                }
                Button {
                    id: rest
                    objectName: "accelRest"
                    readonly property bool open: !!page.unfolded && page.unfolded.tab === page.tab
                    visible: others.all.length > 0; width: inside.width; implicitHeight: page.cardHigh; leftPadding: 14; rightPadding: 14; hoverEnabled: true
                    text: open ? t("More", "更多") : t("More ({n})", "更多（{n}）", {n: others.all.length})
                    // Two of the others are in sight as soon as they are there, and the list goes back to where it was with them; one that was put
                    // on among them stays in sight instead.
                    onClicked: {
                        if (!open) { page.unfolded = {tab: page.tab, kept: cards.rows.filter(page.stays).map(function(row) { return row.id }), top: scroll.contentY}; Qt.callLater(showTwo); return }
                        var was = page.unfolded, grew = cards.rows.some(function(row) { return page.stays(row) && was.kept.indexOf(row.id) < 0 })
                        page.unfolded = null
                        if (grew) settled.restart(); else { inside.forceLayout(); page.glideTo(was.top) }
                    }
                    function showTwo() {        // its own row stays in sight above them
                        inside.forceLayout()
                        var step = page.cardHigh + inside.spacing, end = y + 3 * step - inside.spacing + (others.all.length > 2 && !wardrobe.fold ? 24 : 0)
                        if (end > scroll.contentY + scroll.height) page.glideTo(Math.min(y, Math.ceil((end - scroll.height) / step) * step))
                    }
                    background: Rectangle { radius: 14; color: rest.hovered ? page.tone.pieceOver : page.cardInk; border.width: rest.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: Item {
                        FText { id: restWords; objectName: "accelRestWords"; anchors.verticalCenter: parent.verticalCenter; text: rest.text; wrapMode: Text.NoWrap; font.pixelSize: 15; font.weight: Font.DemiBold; lineHeight: 1 }
                        AccelGlyph { beside: restWords; x: parent.width - width; y: restWords.y + line; size: 16; path: "M6 9l6 6 6-6"; ink: page.quietInk; rotation: rest.open ? 180 : 0 } }
                }
                Repeater {
                    id: others
                    readonly property var all: cards.folded.rest
                    readonly property var makers: rest.open ? all : []
                    model: makers.length
                    AccelCard {
                        required property int index
                        rows: others.makers[index] || []; host: page; width: inside.width
                    }
                }
            }
            Item {      // where what belongs to the chosen piece goes on under the rows (fold)
                id: tail
                readonly property real seen: scroll.height - inside.implicitHeight - 8
                y: inside.implicitHeight + 8 + (seen > 0 && seen < 44 ? seen : 0)       // not a strip of it, with its first word cut
            }
        }
        Rectangle {     // and there is more of it above
            opacity: page.litStart >= scroll.contentY - 1 && page.litStart < scroll.contentY + height ? 0 : 1
            anchors.left: scroll.left; anchors.right: scroll.right; anchors.top: scroll.top; height: page.small ? 12 : 24; visible: scroll.interactive && !scroll.atYBeginning && !wardrobe.fold
            gradient: Gradient { GradientStop { position: 0; color: theme.surface } GradientStop { position: 1; color: Qt.rgba(theme.surface.r, theme.surface.g, theme.surface.b, 0) } }
        }
        Rectangle {     // the list goes on below
            opacity: page.litEnd > scroll.contentY + scroll.height - height && page.litEnd <= scroll.contentY + scroll.height + 1 ? 0 : 1       // never over the chosen row
            objectName: "accelMore"
            anchors.left: scroll.left; anchors.right: scroll.right; anchors.bottom: scroll.bottom; height: page.small ? 12 : 24; visible: scroll.interactive && !scroll.atYEnd && !wardrobe.fold
            gradient: Gradient { GradientStop { position: 0; color: Qt.rgba(theme.surface.r, theme.surface.g, theme.surface.b, 0) } GradientStop { position: 1; color: theme.surface } }
        }
        component More: Rectangle {     // how much more there is, beside whole rows, which do not show it by one that is cut
            property Flickable of
            visible: !!wardrobe.fold && of.interactive && of.height > 18; width: 4; radius: 2; color: page.tone.line
            height: Math.max(18, of.visibleArea.heightRatio * of.height); x: wardrobe.width - 7
            y: of.y + (of.height - height) * Math.max(0, Math.min(1, of.contentY / Math.max(1, of.contentHeight - of.height)))
        }
        More { objectName: "accelMoreRows"; of: scroll }
        More { of: lower }
        Flickable {
            id: lower
            objectName: "accelChosen"
            anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
            anchors.margins: 10; height: wardrobe.under; clip: true; contentHeight: below.implicitHeight; boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
            ScrollBar.vertical: FScrollBar { }
            ColumnLayout {
                id: below
                parent: wardrobe.joined ? tail : lower.contentItem
                width: lower.width; spacing: 8
                Rectangle {
                    id: boxed
                    objectName: "accelAbout"
                    Layout.fillWidth: true; implicitHeight: tune.implicitHeight + 2 * tune.y; radius: 14; color: page.cardInk
                    readonly property bool filled: tune.about !== "" || tune.rows.length > 0 || tune.placed || tune.against !== ""
                    visible: filled
                    ColumnLayout {
                        id: tune
                        x: 14; y: 12; width: parent.width - 28; spacing: 8
                        // Where the kinds take two lines of a small window, the model is read on the pyramid alone: the key below stays in sight.
                        readonly property bool tight: page.small && !tabRow.oneLine && rows.length > 2
                        // All that is said of the chosen piece stands here, once; of the steps, under the pyramid.
                        readonly property string about: page.spot !== "" || page.tab === "sampler" || !page.chosen || page.chosen.kind !== page.tab ? "" : page.sayOf(page.chosen)
                        // Why some of the list cannot be chosen now is said once, not in each row: a small window has no room beside a name.
                        readonly property string against: { for (var i = 0; i < cards.rows.length; i++) if (cards.rows[i].why === "against") return page.whyNot(cards.rows[i]); return "" }
                        readonly property bool placed: page.places.length > 1 && cards.rows.filter(function(row) { return row.can || row.here.length > 0 }).length > 1
                        // Every maker's steps have the same three lines: what one has no choice in is grey, so that nothing comes, goes or moves.
                        readonly property var rows: {
                            if (!page.chosen) return []
                            var row = page.chosen, own = row.params.filter(function(p) { return p.ready && p.type !== "bool" && p.name !== "two_pass" })      // a yes or no goes with the level
                            if (row.kind !== "sampler" || page.another) return own
                            var named = function(name) { return own.filter(function(p) { return p.name === name })[0] }, first = named("steps"), sizes = named("upscale")
                            if (!first) return own.filter(function(p) { return p !== sizes || page.twice(row) })
                            return [first, named("refine_steps") || {name: "refine_steps", type: "int", value: 0, min: 0, max: 0, still: true},
                                    sizes && page.twice(row) && page.levelId !== "" ? sizes : Object.assign({}, sizes || page.anySizes(), {value: sizes ? sizes.value : null, still: true})]
                                .concat(own.filter(function(p) { return ["steps", "refine_steps", "upscale"].indexOf(p.name) < 0 }))
                        }
                        FText {      // one line in a small window: what does not fit is read under the pointer
                            id: says
                            objectName: "accelSays"; visible: tune.about !== "" && !tune.tight; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk; text: tune.about
                            wrapMode: page.small ? Text.NoWrap : Text.Wrap; elide: page.small ? Text.ElideRight : Text.ElideNone
                            HoverHandler { id: overSays }
                            FToolTip { visible: overSays.hovered && says.truncated && !win.dialogShown; text: tune.about }
                        }
                        FText {
                            objectName: "accelSpotSays"; id: spotSays; visible: tune.placed && page.spot !== ""; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk
                            maximumLineCount: page.narrow ? 2 : 99; elide: page.narrow ? Text.ElideRight : Text.ElideNone
                            HoverHandler { id: overSpot }
                            FToolTip { visible: overSpot.hovered && spotSays.truncated && !win.dialogShown; text: spotSays.text }
                            text: page.spot === "attention_window" ? t("Each frame looks at the frames next to it. A choice now changes only Local.", "每一帧看前后相邻的画面。现在选的只换局部。")
                                                                   : t("Text and sound look at the whole video. A choice now changes only Global.", "文字和声音看整段视频。现在选的只换全局。")
                        }
                        FText { objectName: "accelAgainst"; visible: tune.against !== ""; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk; text: tune.against }
                        FText {
                            objectName: "accelNoEffect"
                            readonly property var steps: { for (var i = 0; i < page.layers.length; i++) if (page.layers[i].kind === "sampler") return page.setting(page.layers[i], "steps"); return 0 }
                            Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk
                            visible: page.tab === "step_cache" && !!page.chosen && page.chosen.notes.indexOf("no_effect") >= 0
                            text: t("{cache} has almost no effect with {n} steps", "{n} 步时 {cache} 几乎不起作用", {n: steps, cache: page.chosen ? page.chosen.name : ""})
                        }
                        Rectangle { visible: (tune.rows.length > 0 || tune.placed) && (tune.about !== "" && !tune.tight || page.spot !== "" || tune.against !== ""); Layout.fillWidth: true; implicitHeight: 1; color: page.tone.listLine }
                        GridLayout {      // the choice stands below its name where they do not fit side by side
                            visible: tune.placed; Layout.fillWidth: true; rowSpacing: 6
                            columns: usedFor.implicitWidth + spots.implicitWidth + 12 <= tune.width ? 2 : 1
                            FText { id: usedFor; text: t("Used for", "用在"); wrapMode: Text.NoWrap; color: page.quietInk; Layout.fillWidth: true }
                            Choices {
                                id: spots
                                objectName: "accelSpot"
                                rows: [{id: "both", text: t("Both", "两处")}, {id: "attention_global", text: t("Global", "全局")}, {id: "attention_window", text: t("Local", "局部")}]
                                value: page.spot || "both"
                                onWanted: function(id) { page.place = id === "both" ? "" : id }
                            }
                        }
                        GridLayout {      // two counts stand beside each other where their names are short enough: the list above gets the room
                            id: counts
                            visible: tune.rows.length > 0; Layout.fillWidth: true; rowSpacing: wardrobe.low ? 0 : 4; columnSpacing: 12; uniformCellWidths: true
                            readonly property bool both: tune.rows.filter(function(p) { return p.type === "int" }).length === 2
                            columns: both && !page.small && Math.max(countFont.advanceWidth(t("First pass", "一采")), countFont.advanceWidth(t("Second pass", "二采"))) + 6 + 112 <= (tune.width - 12) / 2 ? 2 : 1
                            FontMetrics { id: countFont; font.family: backend.fontFamily; font.pixelSize: 13 }
                            // A row that comes or goes leaves the others as they are: made anew, a count would forget what was just pressed.
                            property int most: 0
                            readonly property int now: tune.rows.length
                            onNowChanged: most = Math.max(most, now)
                            Component.onCompleted: most = Math.max(most, now)
                            Repeater {
                                model: counts.most
                                GridLayout {      // the name beside its choices, or over them where both do not fit in a line
                                    id: line
                                    visible: index < counts.now
                                    readonly property real across: size ? counts.width : (counts.width - (counts.columns - 1) * counts.columnSpacing) / counts.columns      // of the list around it: its own width follows its columns
                                    columns: size && countFont.advanceWidth(words.upscale) + columnSpacing + picks.implicitWidth > across ? 1 : 99; rowSpacing: 4
                                    required property int index
                                    readonly property var modelData: tune.rows[index] || ({name: "", type: "", value: 0, min: 0, max: 0, choices: []})
                                    readonly property var words: ({steps: page.another ? page.kindWords.sampler : t("First pass", "一采"), refine_steps: t("Second pass", "二采"), strength: t("Strength", "强度"), upscale: t("First-pass size", "一采尺寸")})
                                    // No steps in the second pass is one pass.
                                    readonly property bool second: modelData.name === "refine_steps"
                                    readonly property bool twice: second && page.twice(page.chosen)
                                    readonly property bool none: second && (modelData.still === true || !!page.chosen && page.barred(page.chosen))      // no count of its own changes that
                                    readonly property bool size: modelData.name === "upscale"
                                    Layout.columnSpan: size && counts.columns > 1 ? 2 : 1
                                    Layout.fillWidth: true; Layout.preferredHeight: Math.max(page.small ? 32 : 36, columns === 1 ? implicitHeight + 6 : countName.implicitHeight + 6); Layout.preferredWidth: 1; columnSpacing: page.small ? 4 : counts.columns > 1 ? 6 : 12
                                    // The counts of the second pass that go with this first one, 0 for none: a press goes to the next of them.
                                    readonly property var seconds: page.view.seconds && page.view.seconds.length > 1 ? page.view.seconds : [0, modelData.max]
                                    function tell(value) { if (second) accel.adjust(page.chosen.slots[0], page.chosen.id, value > 0 ? {two_pass: true, refine_steps: value} : {two_pass: false}); else accel.tune(page.chosen.slots[0], page.chosen.id, modelData.name, value) }
                                    FText { id: countName; objectName: "accelCountName"; text: line.words[line.modelData.name] || line.modelData.name; color: page.quietInk; Layout.fillWidth: true; wrapMode: counts.columns > 1 ? Text.NoWrap : Text.Wrap; font.pixelSize: page.small ? 12 : 13 }
                                    Stepper { objectName: "accelSteps"; compact: page.small; visible: line.modelData.type === "int"; what: line.words[line.modelData.name] || ""; value: !visible || line.second && !line.twice ? 0 : line.modelData.value; low: !visible || line.second ? 0 : line.modelData.min; high: !visible || line.none ? 0 : line.second ? line.seconds[line.seconds.length - 1] : line.modelData.max; counts: line.second && page.view.seconds && page.view.seconds.length > 1 ? page.view.seconds : null; about: page.levelId + " " + (page.chosen ? page.chosen.id : "") + " " + line.modelData.name; onWanted: function(value) { line.tell(value) } }
                                    Choices { id: picks; objectName: "accelCountPicks"; tight: counts.columns < 2 || line.size; visible: line.modelData.type === "choice"; enabled: line.modelData.still !== true; opacity: enabled ? 1 : .45; rows: visible ? line.modelData.choices.slice().sort(function(a, b) { return b - a }).map(function(value) { return {id: value, text: line.size && line.modelData.sizes && line.modelData.sizes[value] ? line.modelData.sizes[value].join("×") : value + "×"} }) : []; value: line.modelData.value; onWanted: function(value) { line.tell(value) } }
                                }
                            }
                        }
                        GridLayout {      // as the count rows: the name beside its list, and under it whose it is or that its plugin went
                            id: samplerLine
                            objectName: "accelSampler"
                            readonly property string value: page.samplers && page.samplers.value || ""
                            readonly property string say: !value ? "" : page.goneWord(value) || (page.pluginOf(value) ? t("From the plugin \"{plugin}\"", "来自插件“{plugin}”", {plugin: page.pluginOf(value)}) : "")
                            readonly property var ids: [""].concat(page.samplers ? page.samplers.choices.map(function(one) { return one.id }) : [])
                            visible: page.tab === "sampler" && !!page.samplers && !!page.chosen && page.chosen.kind === "sampler"
                            Layout.fillWidth: true; columns: 2; columnSpacing: 12; rowSpacing: 2
                            FText { objectName: "accelSamplerName"; text: t("Sampler", "采样器"); color: page.quietInk; Layout.fillWidth: true; wrapMode: Text.NoWrap; font.pixelSize: page.small ? 12 : 13 }
                            FComboBox {
                                id: samplerPicks; objectName: "accelSamplerPicks"; Layout.preferredWidth: page.small ? 120 : 160
                                model: [t("Default", "默认")].concat(page.samplers ? page.samplers.choices.map(function(one, _, all) { return all.filter(function(other) { return other.name === one.name }).length > 1 ? one.name + " · " + page.pluginOf(one.id) : one.name }) : [])
                                // A list made anew, as in another language, goes back to its first line: what is on is said again.
                                readonly property int on: Math.max(0, samplerLine.ids.indexOf(samplerLine.value))
                                function keep() { currentIndex = on }
                                onOnChanged: keep(); onModelChanged: keep(); Component.onCompleted: keep()
                                Connections { target: page; function onViewChanged() { samplerPicks.keep() } }
                                implicitHeight: page.small ? 32 : 36; font.pixelSize: page.small ? 12 : 13
                                background: Rectangle { radius: height / 2; color: samplerPicks.hovered ? page.tone.pieceOver : page.tone.well; border.width: samplerPicks.visualFocus ? 2 : 0; border.color: theme.accentHover }
                                Accessible.name: t("Sampler", "采样器")
                                onActivated: function(index) { var id = samplerLine.ids[index]; if (id === samplerLine.value) return; if (id) accel.put("step_rule", id); else accel.take("step_rule", samplerLine.value) }
                            }
                            FText { objectName: "accelSamplerSay"; visible: text !== ""; text: samplerLine.say; Layout.columnSpan: 2; Layout.fillWidth: true; font.pixelSize: 12; color: page.quietInk }
                        }
                    }
                }
                Button {
                    id: openLink
                    objectName: "accelLinkOpen"
                    visible: page.view.links === true && !linkBox.visible
                    Layout.fillWidth: true; implicitHeight: 36; padding: 0; hoverEnabled: true
                    background: Rectangle { radius: 14; color: openLink.hovered ? page.tone.pieceOver : page.cardInk; border.width: openLink.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: Item { Row { anchors.centerIn: parent; spacing: 8
                        AccelGlyph { beside: pasteWords; y: pasteWords.y + line; path: "M12 5v14M5 12h14"; size: 16; ink: page.quietInk }
                        FText { id: pasteWords; anchors.verticalCenter: parent.verticalCenter; text: t("Paste link", "粘贴链接"); wrapMode: Text.NoWrap; font.pixelSize: 13; color: openLink.hovered ? page.tone.bright : page.quietInk } } }
                    Accessible.name: address.Accessible.name
                    onClicked: { linkBox.opened = true; address.forceActiveFocus() }
                }
                // A piece of one's own, at the foot of every kind: a link, what it holds, and one key to add it.
                Rectangle {
                    id: linkBox
                    objectName: "accelLinkBox"
                    Layout.fillWidth: true; implicitHeight: 52; radius: 14; color: page.cardInk; readonly property bool open: page.view.links === true && (!page.small || opened || !!page.link || address.text !== ""); visible: open
                    property bool opened: false          // in a small window it is a key until it is asked for: the list above gets the room
                    border.width: address.activeFocus ? 2 : 0; border.color: theme.accent
                    AccelGlyph { id: chain; x: 14; anchors.verticalCenter: parent.verticalCenter; anchors.verticalCenterOffset: 1; size: 18; ink: address.activeFocus ? theme.accent : page.faintInk
                        path: "M10 14a4 4 0 0 0 6 .5l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6-.5l-3 3a4 4 0 0 0 6 6l1-1" }
                    TextField {
                        id: address
                        objectName: "accelLink"
                        anchors.left: chain.right; anchors.leftMargin: 10; anchors.right: fileKey.left; anchors.rightMargin: 6; height: parent.height
                        padding: 0; verticalAlignment: Text.AlignVCenter; background: null; selectByMouse: true; font.family: backend.fontFamily; font.pixelSize: 14; color: page.tone.bright
                        placeholderTextColor: page.faintInk; selectionColor: theme.accentDim; selectedTextColor: theme.text; maximumLength: 2000
                        placeholderText: page.small || longHint.advanceWidth + 8 > width ? t("Paste link", "粘贴链接") : longHint.text        // cut words say nothing
                        TextMetrics { id: longHint; font: address.font
                            text: page.tab === "sampler" ? t("Paste a LoRA link to add steps", "粘贴 LoRA 链接，添加新步数")
                                : t("Paste a link to add a piece", "粘贴链接，添加{kind}", {kind: page.kindWords[page.tab] || ""}) }
                        Accessible.name: t("Paste a link to add a piece", "粘贴链接，添加{kind}", {kind: page.kindWords[page.tab] || ""})
                        readOnly: page.placing          // the file on its way ends first; Escape gives it up
                        onTextEdited: if (page.link) accel.closeLink()
                        onActiveFocusChanged: if (!activeFocus && page.small) left.restart()
                        Timer { id: left; interval: 300; onTriggered: if (!address.activeFocus && !fileKey.activeFocus && !lookKey.activeFocus && !fileKey.hovered && !lookKey.hovered && !win.dialogShown) linkBox.opened = false }
                        onAccepted: linkBox.look()
                        Keys.onEscapePressed: { text = ""; accel.closeLink(); if (page.small) { linkBox.opened = false; openLink.forceActiveFocus() } }
                        // One that was read already is over: a pasted address takes its place.
                        Keys.onPressed: function(event) { if (page.link && !page.placing && event.matches(StandardKey.Paste)) text = "" }
                    }
                    function look() { if (address.text.trim()) accel.lookLink(address.text); else address.forceActiveFocus() }
                    Button {
                        id: fileKey
                        objectName: "accelLinkFile"
                        enabled: !page.placing
                        width: 36; height: 36; padding: 0; hoverEnabled: true; anchors.right: lookKey.left; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
                        background: Rectangle { radius: 12; color: fileKey.hovered ? page.tone.wellOver : page.tone.stepWell; border.width: fileKey.visualFocus ? 2 : 0; border.color: theme.accentHover }
                        contentItem: Item { AccelGlyph { anchors.centerIn: parent; path: "M4 7a2 2 0 0 1 2-2h3.5l2 2.5H18a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z"; size: 18; ink: page.tone.soft } }
                        Accessible.name: t("Choose a LoRA file on this computer", "选择电脑里的 LoRA 文件")
                        FToolTip { visible: (fileKey.hovered || fileKey.visualFocus) && !win.dialogShown; text: fileKey.Accessible.name }
                        onClicked: page.pickFile(false)
                    }
                    Button {
                        id: lookKey
                        objectName: "accelLinkLook"
                        enabled: !page.placing
                        width: 36; height: 36; padding: 0; hoverEnabled: true; anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
                        background: Rectangle { radius: 12; color: lookKey.hovered ? page.tone.wellOver : page.tone.stepWell; border.width: lookKey.visualFocus ? 2 : 0; border.color: theme.accentHover }
                        contentItem: Item { AccelGlyph { anchors.centerIn: parent; path: "M5 12h14M13 6l6 6-6 6"; size: 18; ink: page.tone.soft } }
                        Accessible.name: t("See what it is", "看看是什么")
                        onClicked: linkBox.look()
                    }
                }
                RowLayout {
                    Layout.fillWidth: true; Layout.leftMargin: 14; Layout.rightMargin: 14; Layout.bottomMargin: 4; spacing: 8; visible: linkSays.text !== ""
                    FText {
                        id: linkSays
                        objectName: "accelLinkSays"
                        Layout.fillWidth: true; font.pixelSize: 13; color: page.link && page.link.state === "failed" ? theme.danger : page.quietInk
                        text: !page.link ? "" : page.link.state === "looking" ? (page.link.address ? t("Reading the link…", "正在读取…") : t("Reading the file…", "正在读取…")) : page.link.state === "placing" ? t("Adding…", "正在添加…") : page.link.state === "failed" ? page.linkWhy(page.link.reason) : ""
                        Accessible.role: Accessible.AlertMessage; Accessible.name: text
                    }
                    Button {
                        id: linkRetry
                        objectName: "accelLinkRetry"; visible: page.linkAgain; padding: 0; implicitHeight: retryWord.implicitHeight; hoverEnabled: true
                        background: Rectangle { color: "transparent"; radius: 4; border.width: linkRetry.visualFocus ? 2 : 0; border.color: theme.accentHover }
                        contentItem: FText { id: retryWord; text: t("Retry", "重试"); wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: linkRetry.hovered ? theme.accentHover : theme.accent }
                        onClicked: accel.lookLink(page.link.address)
                    }
                }
                Rectangle {
                    objectName: "accelFound"
                    visible: !!page.link && page.link.state === "found"
                    Layout.fillWidth: true; implicitHeight: offer.implicitHeight + 28; radius: 14; color: page.cardInk
                    ColumnLayout {
                        id: offer
                        x: 14; y: 14; width: parent.width - 28; spacing: 10
                        readonly property var rows: page.link && page.link.rows ? page.link.rows : []
                        readonly property var able: rows.filter(function(row) { return row.can })
                        readonly property var picked: able.filter(function(row) { return row.file === page.link.chosen })[0] || null
                        readonly property bool on: !!picked && (picked.had === "used" || picked.had === "on")      // nothing is left to do with it
                        Flickable {
                            id: files
                            Layout.fillWidth: true; implicitHeight: Math.min(fileRows.implicitHeight, 214); contentHeight: fileRows.implicitHeight; clip: true
                            boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
                            ScrollBar.vertical: FScrollBar { }
                            Column {
                                id: fileRows
                                width: files.width - (files.interactive ? 10 : 0); spacing: 8
                                Repeater {
                                    model: offer.rows.length
                                    Button {
                                        id: file
                                        required property int index
                                        readonly property var row: offer.rows[index] || ({file: "", name: "", can: false, why: "", bytes: 0, steps: 0, told: true})
                                        readonly property bool on: !!page.link && page.link.chosen === row.file
                                        objectName: "accelFile_" + index
                                        width: fileRows.width; padding: 0; hoverEnabled: true; activeFocusOnTab: row.can
                                        implicitHeight: fileWords.implicitHeight + 4
                                        background: Rectangle { color: "transparent"; radius: 8; border.width: file.visualFocus ? 2 : 0; border.color: theme.accentHover }
                                        contentItem: Item {
                                            Rectangle { id: dot; visible: offer.able.length > 1; y: 6; width: 18; height: 18; radius: 9; color: "transparent"; opacity: file.row.can ? 1 : .4
                                                border.width: file.on ? 5 : 1.5; border.color: file.on ? theme.accent : page.faintInk }
                                            Column {
                                                id: fileWords
                                                x: dot.visible ? 28 : 0; y: 2; width: parent.width - x; spacing: 2
                                                FText { id: fileName; width: parent.width; font.pixelSize: 15; font.weight: Font.Bold; wrapMode: Text.NoWrap; elide: Text.ElideMiddle; color: file.row.can ? theme.text : page.quietInk
                                                    text: file.row.name + (file.row.kind === "lora" && file.row.told ? " " + t("{a} steps", "{a} 步", {a: file.row.steps}) : "") }
                                                FText { visible: file.row.can; width: parent.width; font.pixelSize: 13; color: page.quietInk
                                                    text: [page.small ? "" : page.kindWords.sampler, win.gb(file.row.bytes), file.row.had === "used" && !page.toCome ? t("In use", "使用中") : file.row.had === "on" || file.row.had === "used" ? t("Chosen", "已选") : file.row.had ? t("On the list already", "已在列表中") : t("Can be used", "可以使用")].filter(Boolean).join(" · ") }
                                                FText { objectName: "accelFileUnsure_" + file.index; visible: file.row.can && file.row.sure === false; width: parent.width; font.pixelSize: 13; color: page.quietInk
                                                    text: t("No settings from the author were found. Common settings are used, and results may be poor.", "未找到作者的设置，按常用设置生成，效果可能不理想") }
                                                Row { visible: !file.row.can; width: parent.width; spacing: 6
                                                    AccelGlyph { beside: whyNot; y: line; path: "M12 4 21 20H3zM12 10v4M12 17.2v.1"; ink: theme.warning; size: 16 }
                                                    FText { id: whyNot; objectName: "accelFileWhy_" + file.index; width: parent.width - 22; font.pixelSize: 13; color: page.quietInk; text: page.linkWhy(file.row.why) } }
                                            }
                                        }
                                        Accessible.role: Accessible.RadioButton; Accessible.name: fileName.text; Accessible.checked: on
                                        Accessible.description: !row.can ? page.linkWhy(row.why) : row.sure === false ? t("No settings from the author were found. Common settings are used, and results may be poor.", "未找到作者的设置，按常用设置生成，效果可能不理想") : ""
                                        onClicked: if (row.can) accel.chooseLink(row.file)
                                        FToolTip { visible: (file.hovered || file.visualFocus) && fileName.truncated && !win.dialogShown; text: fileName.text }
                                    }
                                }
                            }
                        }
                        FText { objectName: "accelLinkSteps"; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk; visible: !!offer.picked && !offer.picked.told && !offer.picked.had && offer.picked.sure !== false
                            text: offer.picked ? t("No steps are named, so it starts with {n}. A LoRA for a style is chosen in Create", "没有写步数，先按 {n} 步，添加后可以改。画风 LoRA 请在创作页里添加", {n: offer.picked.steps}) : "" }
                        GridLayout {      // the two keys stand below each other where they do not fit side by side
                            Layout.fillWidth: true; Layout.topMargin: 2; columnSpacing: 8; rowSpacing: 8; layoutDirection: Qt.RightToLeft
                            readonly property bool two: addKey.implicitWidth + dropKey.implicitWidth + 8 <= offer.width
                            columns: two ? 3 : 1
                            Pill { id: addKey; objectName: "accelLinkAdd"; implicitHeight: 36; strong: true; visible: !!offer.picked && !offer.on; Layout.fillWidth: !parent.two; text: offer.picked && offer.picked.had ? t("Use it", "换上") : t("Add", "添加"); onClicked: accel.addLink() }
                            Pill { id: dropKey; objectName: "accelLinkClose"; ground: page.tone.keyIn; implicitHeight: 36; Layout.fillWidth: !parent.two; text: addKey.visible ? t("Cancel", "取消") : t("Close", "关闭"); onClicked: { address.text = ""; accel.closeLink() } }
                            Item { visible: parent.two; Layout.fillWidth: true }
                        }
                    }
                }
            }
        }
    }
    // The chosen one of a long list is in sight, also when it was chosen on the pyramid.
    property var shownCard: null
    property string shownTab: ""
    function reveal(card) {
        if (!card || !card.lit) return
        var before = shownTab === tab
        shownCard = card; shownTab = tab
        toSight(before && !calm)        // a list that has just been opened stands where it belongs
        settled.restart()           // the list may be made anew with it: where the card stands is known a moment later
    }
    // Moved as little as shows it whole: a row that is whole already stays under the pointer.
    function toSight(slowly) {
        if (!glide.running) scroll.snap()
        if (!shownCard || !shownCard.lit) return
        var y = shownCard.mapToItem(inside, 0, 0).y, most = Math.max(0, scroll.contentHeight - scroll.height), to = scroll.contentY
        if (y + shownCard.height > scroll.contentY + scroll.height) to = Math.min(most, y + shownCard.height - scroll.height)
        else if (y < scroll.contentY) to = Math.max(0, y)
        litStart = y; litEnd = y + shownCard.height
        glideTo(to, !slowly)
    }
    property bool rolled: false            // the list went along under the pointer: what has come there says nothing of itself until the pointer moves
    property point pointed: Qt.point(-1, -1)
    function glideTo(top, atOnce) {
        var to = Math.max(0, Math.min(top, scroll.contentHeight - scroll.height))
        if (glide.running && glide.to === to || Math.abs(to - scroll.contentY) < 1) return
        glide.stop()
        if (atOnce || calm) scroll.contentY = to; else { glide.to = to; glide.start() }
    }
    property real litStart: -1             // where the chosen row lies in the list
    property real litEnd: -1
    NumberAnimation { id: glide; target: scroll; property: "contentY"; duration: 180; easing.type: Easing.OutCubic }
    onCardHighChanged: refolded.restart()
    Timer { id: refolded; interval: 80; onTriggered: if (wardrobe.fold) page.toSight() }       // rows of another height: the chosen one is whole again
    Timer { id: settled; interval: 80; onTriggered: page.toSight(!page.calm) }
    // What was found is shown where it will stand, and in sight.
    readonly property string linkState: link ? link.state : ""
    onLinkStateChanged: {
        if (linkState === "found" && link.chosen && kindOf("sampler")) tab = kindOf("sampler").id
        if (linkState === "found" || linkState === "failed") address.selectAll()        // the next one written or pasted takes its place
        if (linkState) toFound.restart()
    }
    Timer { id: toFound; interval: 30; onTriggered: { var view = wardrobe.joined ? scroll : lower; view.contentY = Math.max(0, view.contentHeight - view.height) } }

    // ---- the foot: how long, what for, and the one key ---------------------------------------------------------
    readonly property string line: {
        if (!installed) return t("Available after FreeVideo is installed", "安装 FreeVideo 后可以更换")
        if (!ready) return ""
        if (apply.state === "changing") return ""
        if (apply.state === "cannot") return unstopped(causeWords())
        if (apply.state === "away") return unstopped(apply.missing ? t("The folder \"{name}\" is missing", "文件夹“{name}”不在了", {name: apply.away}) : win.diskProblem("disconnected", diskName(apply.away)))
        if (apply.short > 0) return t("The disk is {size} short", "磁盘空间不足，还差 {size}", {size: win.gb(apply.short < 1e9 ? apply.short : Math.ceil(apply.short / 1e8) * 1e8)})
        if (loading && loading.reason === "disk_space") return t("Not enough disk space", "磁盘空间不足")
        if (loading && loading.reason === "offline") return t("No network. The download continues when it is back", "没有网络，恢复后自动继续下载")
        if (apply.state === "failed" && loading && loading.reason === "taken") return t("The downloaded file is gone. Security software may have removed it", "下载好的文件不见了，可能被安全软件移走")
        if (apply.state === "failed" && loading && loading.reason === "checksum") return t("The downloaded file is damaged. Download it again", "下载的文件有损坏，请重新下载")
        if (apply.state === "failed" && loading && loading.reason === "unusable") return t("This LoRA cannot be used", "此 LoRA 无法使用")      // it is here and whole: more of the same would not help
        var kept = loading && loading.done >= 5e5 ? win.gb(loading.done) : ""          // less than that is nothing to speak of
        if (apply.state === "failed") return !kept ? t("Not finished", "未完成") : t("The download stopped. The {size} already downloaded is kept", "下载中断，已下载的 {size} 会保留", {size: kept})
        if (apply.state === "paused") return !kept ? t("Paused", "已暂停") : t("The {size} already downloaded is kept", "已下载的 {size} 会保留", {size: kept})
        if (loading && loading.state === "downloading") {
            var left = loading.speed > 0 ? Math.max(1, Math.ceil((loading.bytes - loading.done) / loading.speed / 60)) : 0
            var time = left ? t("about {n} min left", "剩余约 {n} 分钟", {n: left}) : ""
            // A whole model: how long it takes is what one wants to know, on one line.
            if (time && !apply.instead && layers.some(function(row) { return row.kind === "model" && coming(row.id) })) return time
            var words = apply.instead ? insteadWords : t("This level stays as it is until the download ends, then it changes by itself", "下载期间这一档照旧，完成后自动更换")
            return time ? words + " · " + time : words
        }
        if (apply.instead) return insteadWords
        if (apply.state === "download" && apply.shared > 0) return apply.shared >= apply.bytes ? t("Files every video needs, downloaded only once", "生成视频必需的文件，只需下载一次") : t("Includes {size} of files every video needs, downloaded only once", "其中 {size} 是生成视频必需的文件，只需下载一次", {size: win.gb(apply.shared)})
        if (apply.state === "lost") return cause.name ? t("The file of {piece} cannot be found", "{piece} 的文件找不到了", {piece: called(cause.name)}) : ""
        if (making && (apply.state !== "same" || waiting)) return unstopped(t("The video being made and those queued are not affected.", "正在生成和已排队的视频不受影响。"))
        if (reading) return slow ? checkWords : ""
        if (unread) return view.estimate && view.estimate.seconds != null ? unseenWords : unreadWords
        if (view.parts) return unstopped(t("Each part of a video made in parts takes {a} + {b} steps.", "分段生成时，每段用 {a} + {b} 步。", {a: view.parts.first, b: view.parts.second}))
        if (apply.state === "ready" && ["weights", "engine", "process"].indexOf(apply.waits) >= 0) return t("The first video after the change takes longer", "更换后，第一条视频用时较长")
        return ""
    }
    function unstopped(words) { return words.replace(/[.。]$/, "") }           // one short line beside a key ends without a full stop, like the others there
    readonly property string insteadWords: t("Using the recommended set for now", "暂时用推荐的加速生成视频")     // a file of the set in use is gone
    readonly property string stoppedWords: t("This level failed twice in a row and was turned off", "连续两次没有成功，这一档已停用")
    readonly property string unreadWords: t("No time estimate yet", "暂时无法给出预计时间")
    readonly property string unseenWords: t("GPU information could not be read", "未能读取显卡信息")      // where there is a time all the same
    readonly property string firstWords: t("Shown after the first video", "第一次生成后显示")      // a time is only that of this set's own videos here
    readonly property string checkWords: t("Checking this computer…", "正在检查这台电脑…")
    // Pressed while a video was being made: the next one uses the set, and until then one may think again.
    property bool waiting: false
    readonly property bool toCome: waiting && apply.state === "same"        // on the page already, not yet in use
    onMakingChanged: if (!making) waiting = false
    readonly property bool troubled: ready && !!loading && (loading.state === "failed" || loading.reason === "disk_space" || loading.reason === "offline") || apply.short > 0 || useless || ready && apply.state === "lost" && !apply.instead && line !== ""
    function diskName(name) { return /^[A-Z]:$/.test(name) ? t("Drive {letter}", "{letter} 盘", {letter: name[0]}) : name }      // a drive of Windows without a name of its own
    readonly property string fetchWords: !fetched(apply.bytes) ? t("Use this acceleration", "使用这个加速") : apply.same && !(apply.shared > 0) ? t("Download again · {size}", "重新下载 · {size}", {size: sizeOf(apply.bytes)}) : t("Download and use · {size}", "下载并使用 · {size}", {size: sizeOf(apply.bytes)})
    readonly property string keyWords: !installed ? t("Install", "安装") : !ready ? "" : ({same: waiting ? t("Changes after this video", "当前视频完成后更换") : t("In use", "使用中"), ready: t("Use this acceleration", "使用这个加速"), lost: t("Add again", "重新添加"),
        download: fetchWords, paused: t("Continue download", "继续下载"), failed: t("Continue download", "继续下载"),
        downloading: loading && loading.reason === "offline" ? t("{n}% downloaded", "已下载 {n}%", {n: percent}) : t("Downloading {n}%", "下载中 {n}%", {n: percent}), cannot: nextWords, away: nextWords, changing: t("Changing…", "正在更换…")})[apply.state] || ""
    function pickFile(again) { address.text = ""; accel.pickFile(t("Choose a LoRA file", "选择 LoRA 文件"), t("LoRA files", "LoRA 文件"), again) }
    // The topmost piece whose file is gone, and then the next one: its kind is opened, and its file is asked for.
    function addAgain() { for (var i = layers.length - 1; i >= 0; i--) if (layers[i].lost) { pick(layers[i].key); break } pickFile(true) }
    Item {
        id: foot
        anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
        anchors.leftMargin: page.small ? 20 : 36; anchors.rightMargin: 20; anchors.bottomMargin: 28
        // Its height does not follow what is said in it: nothing around it moves when the time comes. A second line of words grows upwards.
        height: page.narrow ? right.implicitHeight + (noted.visible ? 10 : 0) : 80 + Math.max(0, right.implicitHeight - 92)
        Item {      // what it is worked out for stands beside the words, and the time under both: it stays where it is while there is none
            id: eta
            // That time is not of a set that cannot be used.
            anchors.left: parent.left; anchors.bottom: parent.bottom; visible: page.ready && page.apply.state !== "cannot"; height: apart ? 104 : 80; width: implicitWidth
            implicitWidth: Math.max(apart ? Math.max(about.implicitWidth, size.width) : size.x + size.width, none ? without.width : figure.implicitWidth)
            readonly property bool apart: page.narrow && about.implicitWidth + 8 + size.implicitWidth > page.side       // no room for both in a line
            readonly property bool awaited: seconds == null && page.reading && page.view.state !== "cannot_run"
            readonly property bool none: seconds == null && !awaited
            readonly property var seconds: page.ready && page.view.estimate ? page.view.estimate.seconds : null
            FText { id: about; objectName: "accelTimeOf"; y: eta.apart ? 0 : size.y + Math.round((size.height - height) / 2); text: t("Estimated time", "预计用时"); wrapMode: Text.NoWrap; font.pixelSize: 13; color: page.quietInk }
            Pill {
                id: size
                objectName: "accelSize"; x: eta.apart ? 0 : about.implicitWidth + 8; anchors.bottom: parent.bottom; anchors.bottomMargin: 52
                letter: 13; implicitHeight: 28; leftPadding: 11; rightPadding: 8; width: Math.min(implicitWidth, page.narrow ? page.side - x : implicitWidth)
                text: page.ready ? page.lasting(page.view.ask.seconds) + " · " + page.sizeName(page.view.ask.pixels) : ""
                Accessible.name: t("Video length and size", "视频时长和尺寸"); Accessible.description: text
                contentItem: Row { spacing: 4
                    FText { id: sizeWords; anchors.verticalCenter: parent.verticalCenter; text: size.text; wrapMode: Text.NoWrap; font.pixelSize: size.letter; lineHeight: 1; color: theme.text }
                    AccelGlyph { beside: sizeWords; y: sizeWords.y + line; size: 13; path: "M6 9l6 6 6-6"; ink: page.quietInk } }
                onClicked: asking.opened ? asking.close() : asking.open()
            }
            FText { id: without; objectName: "accelTimeNone"; visible: eta.none && text !== ""; anchors.bottom: parent.bottom; height: 50; verticalAlignment: Text.AlignVCenter; font.pixelSize: page.small ? 15 : 18; color: page.quietInk
                width: Math.min(implicitWidth, page.narrow ? page.side : foot.width - keys.implicitWidth - 24)
                text: !eta.none || page.view.state === "cannot_run" || page.unread ? "" : page.view.first_use ? page.firstWords : page.unreadWords }
            Row { id: figure; visible: !eta.none; spacing: 6; anchors.bottom: parent.bottom; height: 50
            FText { objectName: "accelTimeAbout"; visible: eta.seconds != null && page.view.sure !== true; text: t("about", "约"); wrapMode: Text.NoWrap; font.pixelSize: 20; anchors.baseline: time.baseline }      // worked out from this set's videos of another size or length
            FText { id: time; objectName: "accelTime"; wrapMode: Text.NoWrap; font.pixelSize: page.narrow && timeFont.advanceWidth(text) > page.side - (eta.seconds != null && page.view.sure !== true ? 60 : 0) ? 21 : page.small ? 30 : 40; font.weight: Font.Bold; height: 50; Accessible.name: about.text + " " + text; lineHeight: 1; verticalAlignment: Text.AlignVCenter
                FontMetrics { id: timeFont; font.family: backend.fontFamily; font.pixelSize: 30; font.weight: Font.Bold }
                text: eta.awaited ? " " : page.span(eta.seconds == null ? 0 : eta.seconds)
                onTextChanged: if (!page.calm && !eta.awaited) newTime.restart()
                NumberAnimation { id: newTime; target: time; property: "opacity"; from: .35; to: 1; duration: 120 }
                Rectangle { objectName: "accelTimeWaits"; visible: eta.awaited; width: page.small ? 116 : 150; height: page.small ? 24 : 32; radius: 8; anchors.verticalCenter: parent.verticalCenter; color: page.tone.waits } } }
        }
        // What a person can do beside the key when something keeps the set from being used.
        component Said: Button {
            id: one
            padding: 0; implicitHeight: word.implicitHeight; hoverEnabled: true
            background: Rectangle { color: "transparent"; radius: 4; border.width: one.visualFocus ? 2 : 0; border.color: theme.accentHover }
            contentItem: FText { id: word; text: one.text; wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: !one.enabled ? page.quietInk : one.hovered ? theme.accentHover : theme.accent }
        }
        component Help: Row {
            spacing: 12; baselineOffset: exporting.baselineOffset
            Said { objectName: parent.visible ? "accelElsewhere" : ""; visible: page.apply.elsewhere === true; text: t("Install location", "安装位置"); onClicked: saving.open() }
            Said { id: exporting; objectName: parent.visible ? "accelExport" : ""; text: t("Export report", "导出报告"); enabled: !win.s.report || win.s.report.status !== "running"; onClicked: win.startReportExport() }
            Said { objectName: parent.visible ? "accelReport" : ""; readonly property bool opened: win.reportOpened(page.problemText, page.problemTitle); enabled: !opened
                   text: opened ? t("Opened", "已打开") : t("Report a problem", "提交问题"); onClicked: backend.reportProblem(page.problemText, page.problemTitle) }
        }
        Column {
            id: right
            readonly property bool helped: page.useless && ["plugin_off", "plugin_stopped", "plugin_removed"].indexOf(page.apply.reason) < 0 || page.ready && page.apply.state === "lost" && page.line !== ""
            readonly property bool under: helped && (page.narrow || said.implicitWidth + 22 + 12 + help.implicitWidth > width)       // the keys on a line of their own
            anchors.right: parent.right; anchors.bottom: parent.bottom; spacing: 8; width: page.narrow ? parent.width : Math.max(keys.implicitWidth, parent.width - (eta.visible ? eta.implicitWidth : 0) - 24)
            Column {
            width: parent.width; visible: page.line !== ""; spacing: 0
            Row {       // in the narrowest window a line of its own, above both sides
                id: noted
                x: page.narrow ? 0 : right.width - width; leftPadding: page.narrow && page.troubled ? 22 : 0; spacing: 6; visible: page.line !== ""; width: Math.min(implicitWidth, parent.width)
                FText { id: said; objectName: "accelLine"; text: page.line; font.pixelSize: 13; color: page.quietInk; horizontalAlignment: page.narrow ? Text.AlignLeft : Text.AlignRight
                    property real first: 0          // how long the first line is: the mark goes with it, also when the words need two
                    onLineLaidOut: function(line) { if (line.number === 0) first = line.implicitWidth }
                    // The keys after it are never cut: the words get what those leave.
                    readonly property real beside: { var sum = 0; for (var i = 0; i < noted.children.length; i++) { var key = noted.children[i]; if (key !== said && key.visible) sum += key.implicitWidth + 6 + key.leftPadding } return sum }
                    width: Math.min(implicitWidth, right.width - (page.troubled ? 22 : 0) - beside); Accessible.role: Accessible.AlertMessage; Accessible.name: text
                    AccelGlyph { objectName: "accelMark"; visible: page.troubled; path: "M12 4 21 20H3zM12 10v4M12 17.2v.1"; ink: theme.warning; size: 16
                        x: page.narrow ? -22 : parent.width - Math.min(parent.first, parent.width) - 22; beside: said; y: line }
                    SequentialAnimation { id: blink; loops: page.calm ? 1 : 2; NumberAnimation { target: said; property: "opacity"; to: .25; duration: 110 } NumberAnimation { target: said; property: "opacity"; to: 1; duration: 190 } }
                }
                Button {
                    id: again
                    objectName: "accelCheckAgain"; anchors.baseline: said.baseline; visible: page.unread && (page.line === page.unreadWords || page.line === page.unseenWords); padding: 0; implicitHeight: againWord.implicitHeight; hoverEnabled: true
                    background: Rectangle { color: "transparent"; radius: 4; border.width: again.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: FText { id: againWord; text: t("Retry", "重试"); wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: again.hovered ? theme.accentHover : theme.accent }
                    onClicked: accel.check()
                }
                Button {
                    id: elsewhere
                    objectName: "accelElsewhere"; anchors.baseline: said.baseline; visible: page.apply.elsewhere === true && !right.helped; leftPadding: 4; rightPadding: 0; topPadding: 0; bottomPadding: 0; implicitHeight: elsewhereWord.implicitHeight; hoverEnabled: true
                    background: Rectangle { color: "transparent"; radius: 4; border.width: elsewhere.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: FText { id: elsewhereWord; text: t("Install location", "安装位置"); wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: elsewhere.hovered ? theme.accentHover : theme.accent }
                    onClicked: saving.open()
                }
                Button {
                    // To the list of what the models take on the disk, where some of it can go.
                    id: makeRoom
                    objectName: "accelMakeRoom"; anchors.baseline: said.baseline; visible: page.ready && (page.apply.short > 0 || !!page.loading && page.loading.reason === "disk_space"); leftPadding: 4; rightPadding: 0; topPadding: 0; bottomPadding: 0; implicitHeight: makeRoomWord.implicitHeight; hoverEnabled: true
                    background: Rectangle { color: "transparent"; radius: 4; border.width: makeRoom.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: FText { id: makeRoomWord; text: t("Clean up…", "清理…"); wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: makeRoom.hovered ? theme.accentHover : theme.accent }
                    onClicked: win.showFiles()
                }
                Help { id: help; visible: right.helped && !right.under; leftPadding: 6; anchors.baseline: said.baseline }
            }
            Help { visible: right.under; x: page.narrow ? 0 : right.width - width }
            }
            Item {
            anchors.right: parent.right; width: keys.width; height: page.narrow ? Math.max(eta.visible ? eta.height : page.apply.state === "cannot" ? 0 : 80, keys.height + (above.visible ? 52 : 0)) : keys.height
            component GiveUp: Pill { objectName: visible ? "accelStop" : ""; text: t("Cancel download", "取消下载"); onClicked: accel.stop() }
            component TakeBack: Pill { objectName: visible ? "accelTakeBack" : ""; text: t("Cancel", "取消"); onClicked: { page.waiting = false; page.asked = false; accel.takeBack() } }
            Item {      // the second key of the narrowest window, where both do not fit beside each other
                id: above
                readonly property real most: keys.stops ? stop.implicitWidth : keys.takes ? takeBack.implicitWidth : 0
                visible: page.narrow && most > 0 && most + 8 + go.implicitWidth > wardrobe.width
                width: parent.width; height: 44
                GiveUp { visible: above.visible && keys.stops; width: parent.width }
                TakeBack { visible: above.visible && !keys.stops; width: parent.width }
            }
            RowLayout {      // as wide as the wardrobe above, wherever the keys leave room; in the narrowest window never wider
                id: keys
                // Paused, stopped, or another set is looked at meanwhile: the download is given up, and what is in use stays.
                readonly property bool stops: !!page.loading && ["paused", "failed", "same", "lost"].indexOf(page.apply.state) >= 0
                readonly property bool takes: page.waiting && page.apply.state === "same" && !page.loading
                anchors.right: parent.right; anchors.bottom: parent.bottom; spacing: 8; width: page.narrow ? wardrobe.width : Math.max(wardrobe.width, implicitWidth)
                RoundKey { filled: true; visible: page.apply.state === "downloading" && !!page.loading && page.loading.ours === true; objectName: "accelPause"; width: 44; height: 44; path: "M9 6v12M15 6v12"; tip: t("Pause", "暂停"); onClicked: accel.pause() }
                GiveUp { id: stop; Layout.fillWidth: page.narrow; visible: keys.stops && !above.visible }
                TakeBack { id: takeBack; Layout.fillWidth: page.narrow; visible: keys.takes && !above.visible }
                Pill {
                    id: go
                    objectName: "accelGo"
                    // What is in use says so in its row: no key is there for what is done already.
                    strong: true; visible: text !== "" && !(page.installed && page.apply.state === "same" && !page.waiting); Layout.fillWidth: true; Layout.minimumWidth: page.narrow ? 0 : Math.max(140, implicitWidth)
                    // As wide as the wardrobe and no wider: the words give way there, never the size.
                    leftPadding: page.narrow ? 16 : 26
                    text: page.narrow && page.apply.state === "download" && page.fetched(page.apply.bytes) && goFont.advanceWidth(page.keyWords) + 2 * leftPadding > wardrobe.width ? t("Download", "下载") + " · " + win.gb(page.apply.bytes) : page.keyWords
                    Accessible.name: page.keyWords
                    FontMetrics { id: goFont; font.family: backend.fontFamily; font.pixelSize: 15; font.weight: Font.Bold }
                    readonly property bool quiet: page.installed && ["same", "downloading", "changing"].indexOf(page.apply.state) >= 0
                    readonly property bool waits: page.installed && page.reading && !page.known && !quiet
                    readonly property bool adding: page.apply.state === "lost" && page.placing       // the file is on its way
                    enabled: !quiet && !waits && !adding && !(page.useless && page.reading)
                    opacity: waits || adding ? .45 : 1
                    HoverHandler { id: over }
                    FToolTip { visible: go.waits && over.hovered && !win.dialogShown; text: page.checkWords }
                    Accessible.description: page.useless ? page.line : ""
                    onClicked: { if (!page.installed) page.installAsked(); else if (page.useless) { if (page.nextStep === "plugin") accel.turnOn(page.view.plugins[page.cause.id].plugin); else if (page.nextStep === "retry") accel.check(); else accel.mend() } else if (page.apply.state === "lost") page.addAgain(); else { page.asked = !page.making; page.waiting = page.making && page.apply.state === "ready"; accel.use() } }
                    background: Rectangle {
                        radius: 22; color: page.installed && page.apply.state === "same" ? "transparent" : page.apply.state === "downloading" ? page.tone.load : page.apply.state === "changing" ? page.tone.loaded : go.hovered ? page.tone.goOver : theme.accent
                        border.width: go.visualFocus ? 2 : page.waiting && page.apply.state === "same" ? 1.5 : 0; border.color: theme.accentHover
                        Rectangle {      // the key is the bar
                            visible: page.apply.state === "downloading"; radius: 22; height: parent.height; width: Math.max(44, parent.width * page.percent / 100); color: page.tone.loaded
                        }
                    }
                    contentItem: FText { text: go.text; wrapMode: Text.NoWrap; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; font.pixelSize: 15; fontSizeMode: page.narrow ? Text.HorizontalFit : Text.FixedSize; minimumPixelSize: 12; font.weight: Font.Bold
                        color: !page.installed ? page.tone.goInk : page.apply.state === "same" ? page.waiting ? page.tone.bright : page.tone.used : page.apply.state === "downloading" || page.apply.state === "changing" ? page.tone.bright : page.tone.goInk }
                }
            }
            }
        }
    }
    function sizeName(pixels) { return pixels > .9 && pixels < 1.1 ? "1M" : pixels + "M" }

    // What the time is worked out for.
    Popup {
        id: asking
        // It belongs to its key: a press anywhere else closes it, and so does the key. The shape is not asked for: at one size it hardly changes the number of pixels.
        objectName: "accelAsking"
        parent: size; width: 320; padding: 18; y: -10 - height; focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        background: Sheet { MouseArea { anchors.fill: parent; onPressed: forceActiveFocus() } }      // a press beside the field is done with it too
        onAboutToHide: length.finish(true)
        readonly property var ask: page.ready ? page.view.ask : ({seconds: 5, ratio: "16:9", pixels: .98})
        readonly property var asks: page.ready && page.view.asks || [.5, .75, .98, 1.5, 2]          // those the video model has
        contentItem: ColumnLayout {
            spacing: 14
            RowLayout {
                spacing: 10
                Item {
                Layout.fillWidth: true; implicitHeight: 36
                // It makes way where what is said beside it needs its room.
                FText { id: lengthWord; objectName: "accelLengthWord"; text: t("Length", "时长"); color: page.quietInk; wrapMode: Text.NoWrap; anchors.verticalCenter: parent.verticalCenter; visible: !lasts.text || implicitWidth + 10 + lasts.implicitWidth <= parent.width }
                // From a minute up the seconds are read as minutes too, while they are typed as well.
                FText {
                    id: lasts
                    objectName: "accelLengthSays"; x: lengthWord.visible ? lengthWord.implicitWidth + 10 : 0; width: parent.width - x; anchors.baseline: lengthWord.baseline; color: page.quietInk; font.pixelSize: 13; wrapMode: Text.NoWrap; elide: Text.ElideRight
                    property string end: ""
                    readonly property int seconds: length.typing ? length.written === null ? 0 : length.written : length.now
                    text: end === "high" ? t("Up to 2 hours", "最长 2 小时") : end === "low" ? t("At least 2 s", "最短 2 秒")
                        : seconds >= 60 && seconds <= length.high ? page.lasting(seconds) : ""
                    Timer { id: soon; interval: 4000; onTriggered: lasts.end = "" }
                }
                }
                Stepper {
                    id: length
                    objectName: "accelLength"; typed: true; ground: page.tone.wellUp; what: t("Length", "时长"); value: asking.ask.seconds; low: 2; high: 7200; shown: t("{n} s", "{n} 秒", {n: now})
                    onWanted: function(value) { accel.setAsk(value, "16:9", asking.ask.pixels) }
                    onBrought: function(end) { lasts.end = end; soon.restart() }
                    onTypingChanged: if (typing) lasts.end = ""
                }
            }
            FText { visible: sizes.visible; text: t("Size", "清晰度"); color: page.quietInk }
            RowLayout {
                id: sizes
                visible: asking.asks.length > 1
                spacing: 6; Layout.fillWidth: true
                Repeater {
                    model: asking.asks
                    Button {
                        id: pixels
                        required property real modelData
                        objectName: "accelPixels_" + modelData
                        readonly property bool on: Math.abs(modelData - asking.ask.pixels) < .01
                        Layout.fillWidth: true; Layout.preferredWidth: 1; implicitHeight: 36; padding: 0; hoverEnabled: true
                        background: Rectangle { radius: 10; color: pixels.on ? theme.accent : pixels.hovered ? page.tone.choiceOver : page.tone.choice; border.width: pixels.visualFocus ? 2 : 0; border.color: page.tone.bright }
                        contentItem: FText { text: page.sizeName(pixels.modelData); font.pixelSize: 13; font.weight: pixels.on ? Font.Bold : Font.Normal; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; color: pixels.on ? page.tone.goInk : page.tone.plain }
                        Accessible.role: Accessible.RadioButton; Accessible.name: page.sizeName(modelData); Accessible.checked: on
                        onClicked: { length.finish(true); accel.setAsk(length.now, "16:9", modelData) }
                    }
                }
            }
        }
    }

    Popup {
        id: pasting
        objectName: "accelPasting"
        property string wrong: ""       // why the code was not taken: it stays until the code is changed, and the field stays where it is
        parent: Overlay.overlay; x: Math.round(((parent ? parent.width : 0) - width) / 2); y: Math.round(((parent ? parent.height : 0) - height + (wrong ? wrongWords.height + 8 : 0)) / 2)
        modal: true; focus: true; width: Math.min(420, page.width - 32); padding: 24
        background: Sheet { radius: 20 }
        Overlay.modal: Rectangle { color: page.tone.veil }
        // A whole code opens out under its field: what it changes, each to be left out. Nothing is changed or fetched until the key.
        property bool hurried: false             // the key was pressed before the code was read: put it on as it comes
        readonly property var found: page.ready && page.view.code ? page.view.code : null
        readonly property var rows: found ? found.rows : []
        // What is not in the code, or is still looked for in its repository: that kind stays as it is on the page.
        readonly property var missing: !found ? [] : (found.waits ? [Object.assign({waits: true}, found.waits)] : []).concat(found.left)
        readonly property bool alike: !!found && !rows.length && !missing.length
        onAboutToShow: { toast.opacity = 0; wrong = ""; hurried = false }
        onOpened: { code.text = ""; code.forceActiveFocus() }
        onClosed: { reads.stop(); hurried = false; accel.closeCode() }
        function put() {
            if (alike) close()
            else if (found && !reads.running && found.waits) hurried = true
            else if (found && !reads.running) { if (found.picked) { accel.wearCode(); close() } }
            else if (code.text.trim()) { reads.stop(); hurried = true; accel.readCode(code.text) }
        }
        function wear(code) { hurried = false; if (code.picked) { accel.wearCode(); close() } }        // nothing of it can be put on: it stays open and says why
        Timer { id: reads; interval: 120; onTriggered: accel.tryCode(code.text) }
        contentItem: ColumnLayout {
            spacing: 16
            FText { objectName: "accelCodeTitle"; Layout.fillWidth: true; text: t("Paste a share code", "粘贴分享码"); font.pixelSize: theme.section; font.weight: Font.DemiBold; wrapMode: Text.NoWrap; elide: Text.ElideRight }
            FField { id: code; objectName: "accelCode"; Layout.fillWidth: true; implicitHeight: 46; placeholderText: "FV-"; onTextChanged: { pasting.wrong = ""; pasting.hurried = false; if (pasting.opened) reads.restart() } onAccepted: pasting.put()
                Keys.onDownPressed: { for (var i = 0; i < pieces.count; i++) if (pieces.itemAt(i).enabled) { pieces.itemAt(i).forceActiveFocus(Qt.TabFocusReason); return } } }
            FText { id: wrongWords; objectName: "accelCodeWrong"; visible: text !== ""; text: pasting.wrong; Layout.fillWidth: true; Layout.topMargin: -8; font.pixelSize: 13; color: theme.danger; Accessible.role: Accessible.AlertMessage; Accessible.name: text }
            FText { objectName: "accelCodeSame"; visible: pasting.alike; text: t("The same as this level", "和这一档一样"); font.pixelSize: 15; font.weight: Font.DemiBold }
            FText { objectName: "accelCodeNewer"; visible: !!pasting.found && pasting.found.newer > 0; Layout.fillWidth: true; Layout.topMargin: -6; font.pixelSize: 13; color: page.quietInk
                text: pasting.found ? page.newerWords(pasting.found.newer) : "" }
            GridLayout {
                id: sums
                visible: pasting.rows.length + pasting.missing.length > 0; columns: 2; rowSpacing: 4; columnSpacing: 12
                readonly property var made: pasting.found ? pasting.found.made : ({seconds: null, delta: null, bytes: 0, first_use: false, sure: false})
                readonly property bool timed: made.seconds != null
                readonly property real gap: made.delta == null ? 0 : made.delta
                FText { objectName: "accelCodeName"; Layout.fillWidth: true; text: pasting.found && pasting.found.name ? pasting.found.name : t("Shared level", "分享来的一档"); wrapMode: Text.NoWrap; elide: Text.ElideRight; font.pixelSize: 15; font.weight: Font.DemiBold }
                FText { objectName: "accelCodeTime"; text: sums.timed ? (sums.made.sure ? "" : t("about", "约") + " ") + page.span(sums.made.seconds) : sums.made.first_use ? page.firstWords : ""; wrapMode: Text.NoWrap; font.pixelSize: 15; font.weight: Font.DemiBold; Layout.alignment: Qt.AlignRight }
                FText { objectName: "accelCodeBytes"; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk; text: sums.made.bytes > 0 ? t("Download {size} more", "还要下载 {size}", {size: win.gb(sums.made.bytes)}) : t("Nothing to download", "不用下载") }
                FText { wrapMode: Text.NoWrap; font.pixelSize: 13; Layout.alignment: Qt.AlignRight; color: sums.gap < -1 ? page.tone.good : page.quietInk
                    text: !sums.timed || sums.made.delta == null ? "" : Math.abs(sums.gap) < 1 ? t("As fast as now", "和现在一样快") : sums.gap < 0 ? t("{time} faster than now", "比现在快 {time}", {time: page.span(-sums.gap)}) : t("{time} slower than now", "比现在慢 {time}", {time: page.span(sums.gap)}) }
            }
            Rectangle {
                visible: pasting.rows.length + pasting.missing.length > 0
                Layout.fillWidth: true; radius: 12; color: page.tone.list; implicitHeight: list.height + (sameWords.visible ? sameWords.height : 0)
                Flickable {
                    id: list
                    width: parent.width; contentHeight: lines.height; clip: true; boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
                    height: Math.min(contentHeight, 220, Math.max(88, (pasting.parent ? pasting.parent.height : 600) - 48 - 330))
                    ScrollBar.vertical: FScrollBar { }
                    function see(item) { contentY = Math.max(0, Math.min(Math.max(contentY, item.y + item.height - height), item.y)) }
                    Column {
                        id: lines
                        width: parent.width
                        Repeater {
                            id: pieces
                            model: pasting.rows.length
                            Button {
                                id: piece
                                required property int index
                                readonly property var row: pasting.rows[index] || ({name: "", params: [], places: [], slots: [], can: false, gone: false, ticked: false, bytes: 0, why: ""})
                                readonly property string gains: !row.can ? page.whyNot(row) : row.against ? t("Not together with {piece}", "不能和 {piece} 一起用", {piece: called(row.against)}) : [row.instead || Math.abs(row.delta || 0) >= 1 ? page.apart(row) : "", row.host && row.bytes > 0 ? page.siteOf(row.host) : "", row.bytes > 0 ? win.gb(row.bytes) : ""].filter(Boolean).join(" · ") || (row.gone ? "" : page.lineOf(row.line))
                                objectName: "accelCodeRow_" + index
                                width: lines.width; height: 44; padding: 0; hoverEnabled: true; enabled: row.can; focusPolicy: Qt.StrongFocus
                                background: Rectangle { color: piece.hovered ? page.tone.listOver : "transparent"; radius: 12; border.width: piece.visualFocus ? 2 : 0; border.color: theme.accentHover
                                    Rectangle { visible: piece.index > 0; x: 14; width: parent.width - 28; height: 1; color: page.tone.listLine } }
                                contentItem: Item {
                                    Rectangle { id: tick; x: 14; anchors.verticalCenter: parent.verticalCenter; width: 18; height: 18; radius: 5; opacity: piece.row.can ? 1 : .5
                                        color: piece.row.ticked ? theme.accent : "transparent"; border.width: piece.row.ticked ? 0 : 1.5; border.color: page.faintInk
                                        AccelGlyph { visible: piece.row.ticked; anchors.centerIn: parent; size: 14; path: "M5 12.5l4.5 4.5L19 7.5"; ink: page.tone.goInk } }
                                    FText { id: pieceName; anchors.left: tick.right; anchors.leftMargin: 12; anchors.right: gain.left; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter; wrapMode: Text.NoWrap; elide: Text.ElideRight
                                        text: piece.row.gone ? t("Without {piece}", "不用 {piece}", {piece: piece.row.name}) : [page.titleOf(piece.row), page.placeOf(piece.row)].filter(Boolean).join(" · "); color: !piece.row.can ? page.offInk : piece.row.ticked ? theme.text : page.quietInk }
                                    FText { id: gain; anchors.right: parent.right; anchors.rightMargin: 14; anchors.verticalCenter: parent.verticalCenter; width: Math.min(implicitWidth, parent.width - pieceName.x - 14 - 10 - Math.min(pieceName.implicitWidth, 60)); wrapMode: Text.NoWrap; elide: Text.ElideRight; font.pixelSize: 13
                                        text: piece.gains; color: !piece.row.can ? page.offInk : !piece.row.against && page.view.measured && piece.row.delta < -1 ? page.tone.good : page.quietInk }
                                }
                                Accessible.role: Accessible.CheckBox; Accessible.name: pieceName.text; Accessible.checked: row.ticked; Accessible.description: gains
                                onClicked: accel.tickCode(row.index, !row.ticked)
                                onActiveFocusChanged: if (activeFocus) list.see(piece)
                                function next(by) { for (var i = index + by; i >= 0 && i < pieces.count; i += by) if (pieces.itemAt(i).enabled) { pieces.itemAt(i).forceActiveFocus(Qt.TabFocusReason); return } if (by < 0) code.forceActiveFocus() }
                                Keys.onDownPressed: next(1)
                                Keys.onUpPressed: next(-1)
                                Keys.onReturnPressed: pasting.put()
                            }
                        }
                        Repeater {      // no tick: there is nothing to choose
                            model: pasting.missing.length
                            Item {
                                id: absent
                                required property int index
                                readonly property var row: pasting.missing[index] || ({slot: ""})
                                readonly property var kind: page.kindOf(row.slot)
                                objectName: "accelCodeMissing_" + index
                                property string words: [absentName.text, absentWhy.text].join(" ")
                                width: lines.width; height: Math.max(44, absentWhy.implicitHeight + 20)
                                Rectangle { visible: absent.index > 0 || pasting.rows.length > 0; x: 14; width: parent.width - 28; height: 1; color: page.tone.listLine }
                                FText { id: absentName; x: 46; width: Math.min(implicitWidth, parent.width * .42); anchors.verticalCenter: parent.verticalCenter; wrapMode: Text.NoWrap; elide: Text.ElideRight; color: page.quietInk
                                    text: absent.row.name || (absent.kind ? page.kindWords[absent.kind.id] : t("Unknown", "认不出的配件")) }
                                FText { id: absentWhy; anchors.right: parent.right; anchors.rightMargin: 16; anchors.verticalCenter: parent.verticalCenter; width: Math.min(implicitWidth, parent.width - 58 - absentName.width - 10); horizontalAlignment: Text.AlignRight; font.pixelSize: 13; color: page.quietInk
                                    text: absent.row.waits ? t("Reading the link…", "正在读取…") : absent.row.plugin ? t("Needs the plugin \"{plugin}\"", "需要插件“{plugin}”", {plugin: absent.row.plugin.name}) : absent.row.why ? page.linkWhy(absent.row.why) : t("Not included; yours is kept", "未包含，沿用现在的") }
                                Accessible.role: Accessible.StaticText; Accessible.name: words
                            }
                        }
                    }
                }
                FText { id: sameWords; objectName: "accelCodeStays"; anchors.top: list.bottom; x: 14; width: parent.width - 28; height: implicitHeight + 24; verticalAlignment: Text.AlignVCenter; visible: !!pasting.found && pasting.found.same.length > 0; font.pixelSize: 13; color: page.faintInk
                    text: pasting.found ? pasting.found.same.length === 1 ? t("{names} stays as it is", "{names} 和现在一样", {names: pasting.found.same[0]}) : t("{names} stay as they are", "{names} 和现在一样", {names: page.together(pasting.found.same)}) : "" }
            }
            RowLayout {
                spacing: 10; Item { Layout.fillWidth: true }
                Pill { objectName: "accelCodeClose"; text: pasting.alike ? t("Close", "关闭") : t("Cancel", "取消"); onClicked: pasting.close() }
                Pill { objectName: "accelCodeUse"; visible: !pasting.alike; strong: true; text: t("Try it on", "换上看看"); enabled: pasting.found ? pasting.found.picked > 0 && !pasting.found.waits : code.text.trim() !== ""; onClicked: pasting.put() }
            }
        }
    }

    // Where new models are saved: the disks of this computer, or a folder. What is here already stays where it is.
    Popup {
        id: saving
        objectName: "accelPlaces"
        parent: Overlay.overlay; x: Math.round(((parent ? parent.width : 0) - width) / 2); y: Math.round(((parent ? parent.height : 0) - height) / 2)
        modal: true; focus: true; padding: 24
        width: Math.min(Math.max(460, savingKeys.implicitWidth + 48), page.width - 32, (parent ? parent.width : 500) - 32)      // wide enough for its keys in every language
        background: Sheet { radius: 20 }
        Overlay.modal: Rectangle { color: page.tone.veil }
        property bool going: false               // the key was pressed: it closes once the place is taken
        readonly property var where: page.ready && page.view.where ? page.view.where : null
        readonly property var rows: where ? where.rows : []
        readonly property var picked: { for (var i = 0; where && i < rows.length; i++) if (rows[i].path === where.chosen) return rows[i]; return null }
        readonly property bool listed: rows.some(function(row) { return row.other })
        onWhereChanged: if (going && !where) close()
        onListedChanged: if (listed) Qt.callLater(function() { disks.contentY = Math.max(0, disks.contentHeight - disks.height) })       // the folder just chosen
        onAboutToShow: { toast.opacity = 0; going = false; accel.lookPlaces() }
        onClosed: { going = false; accel.closePlaces() }
        // The question about the unused files is the settings' own; when they are gone there is more room.
        readonly property bool spare: win.upgrade.status === "releasable" && win.upgrade.release_bytes > 0
        readonly property bool freed: win.upgrade.status === "complete"
        onFreedChanged: if (freed && opened) accel.lookPlaces()
        component Place: Button {
            id: place
            property var row: ({name: "", here: false, free: null, problem: "", enough: false, path: null})
            property bool folder: false          // the row that opens the system's window
            readonly property bool on: !!saving.picked && saving.picked.path === row.path
            readonly property bool can: folder || !row.problem
            Layout.fillWidth: true; implicitHeight: Math.max(56, placeWords.implicitHeight + 24); padding: 0; hoverEnabled: true; enabled: can
            background: Rectangle { radius: 12; color: place.on ? page.tone.pieceOn : place.hovered ? page.tone.listOver : page.tone.list
                border.width: place.on || place.visualFocus ? 2 : 0; border.color: place.visualFocus && !place.on ? theme.accentHover : theme.accent }
            contentItem: Item {
                Rectangle { id: dot; x: 16; anchors.verticalCenter: parent.verticalCenter; width: 18; height: 18; radius: 9; color: place.on ? theme.accent : "transparent"; opacity: place.can ? 1 : .5; border.width: place.on ? 0 : 1.5; border.color: page.faintInk
                    Rectangle { visible: place.on; anchors.centerIn: parent; width: 8; height: 8; radius: 4; color: page.tone.pieceOn } }
                Column {
                    id: placeWords
                    anchors.left: dot.right; anchors.leftMargin: 12; anchors.right: free.visible ? free.left : parent.right; anchors.rightMargin: free.visible ? 10 : 16; anchors.verticalCenter: parent.verticalCenter; spacing: 2
                    Row {
                        width: parent.width; spacing: 8
                        FText { id: placeName; text: place.row.name ? page.diskName(place.row.name) : t("Other folder…", "其他文件夹…"); font.pixelSize: 15; wrapMode: Text.NoWrap; elide: Text.ElideMiddle
                            width: Math.min(implicitWidth, parent.width - (present.visible ? present.implicitWidth + 8 : 0)); color: place.can ? theme.text : page.offInk }
                        FText { id: present; visible: place.row.here; text: t("Current place", "现在的位置"); font.pixelSize: 13; wrapMode: Text.NoWrap; anchors.baseline: placeName.baseline; color: place.can ? page.quietInk : page.offInk }
                    }
                    FText { id: reason; visible: text !== ""; width: parent.width; font.pixelSize: 13; color: page.offInk; text: page.placeProblem(place.row.problem) }
                }
                FText { id: free; visible: place.can && place.row.free != null; anchors.right: parent.right; anchors.rightMargin: 16; anchors.verticalCenter: parent.verticalCenter; wrapMode: Text.NoWrap; font.pixelSize: 13
                    text: visible ? t("{free} available", "可用 {free}", {free: win.bytes(place.row.free)}) : ""; color: place.row.enough ? page.quietInk : theme.warning }
            }
            Accessible.role: Accessible.RadioButton; Accessible.name: placeName.text; Accessible.checked: on; Accessible.description: [present.visible ? present.text : "", free.text, reason.text].filter(Boolean).join(" ")
            onClicked: folder ? accel.otherPlace(t("Choose folder", "选择文件夹")) : accel.choosePlace(row.path)
        }
        contentItem: ColumnLayout {
            spacing: 14
            ColumnLayout {
                spacing: 6; Layout.fillWidth: true
                FText { text: t("Install location", "安装位置"); font.pixelSize: theme.section; font.weight: Font.DemiBold; Layout.fillWidth: true }
            }
            Flickable {
                id: disks
                Layout.fillWidth: true; contentHeight: diskRows.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
                Layout.preferredHeight: Math.min(contentHeight, Math.max(120, (saving.parent ? saving.parent.height : 600) - 48 - 270))
                ScrollBar.vertical: FScrollBar { }
                ColumnLayout {
                    id: diskRows
                    width: disks.width; spacing: 8
                    FText { objectName: "accelPlacesLook"; visible: !!saving.where && saving.where.looking && !saving.rows.length; text: page.checkWords; font.pixelSize: 13; color: page.quietInk; Layout.fillWidth: true }
                    Repeater {
                        model: saving.rows.length
                        Place { required property int index; objectName: "accelPlace_" + index; row: saving.rows[index] || ({name: "", here: false, free: null, problem: "", enough: false, path: null}) }
                    }
                    Place { objectName: "accelPlaceOther"; folder: true }
                }
            }
            RowLayout {
                visible: saving.spare; spacing: 10; Layout.fillWidth: true
                FText { objectName: "accelPlacesSpare"; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk; text: t("Unused model files: about {size}", "没在使用的模型文件约 {size}", {size: win.bytes(win.upgrade.release_bytes || 0)}) }
                Button {
                    id: spareKey
                    objectName: "accelPlacesDelete"; enabled: win.s.can_manage && !win.upgrade.busy; padding: 0; implicitHeight: spareWord.implicitHeight; hoverEnabled: true; opacity: enabled ? 1 : .5
                    background: Rectangle { color: "transparent"; radius: 4; border.width: spareKey.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: FText { id: spareWord; text: t("Delete…", "删除…"); wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: spareKey.hovered ? theme.accentHover : theme.accent }
                    onClicked: win.releaseConfirm = true
                }
            }
            RowLayout {
                id: savingKeys
                spacing: 10; Layout.topMargin: 2; Item { Layout.fillWidth: true }
                Pill { objectName: "accelPlacesClose"; text: t("Cancel", "取消"); onClicked: saving.close() }
                Pill { objectName: "accelPlacesUse"; strong: true; text: page.fetchWords; enabled: !!saving.picked && saving.picked.enough && !saving.going; onClicked: { saving.going = true; page.asked = !page.making; accel.saveThere() } }
            }
        }
    }

    Rectangle {
        id: toast
        property string words: ""
        property string brief: ""           // the same in fewer words
        property bool undo: false
        property bool restore: false
        property bool alone: false          // it is about one level, or the five
        property bool too: false            // with the key that changes the others as well
        function say(text, undo, restore) { if (!text) return; toast.words = text; toast.undo = !!undo; toast.restore = !!restore; toast.alone = toast.too = false; toast.brief = ""; opacity = 1; clock.interval = undo || restore ? 5000 : 2600; clock.restart() }
        // There is time to look at another level and then to press for the others.
        function tell(text, too, undo, brief) { say(text, undo, false); toast.alone = true; toast.too = too; toast.brief = brief; clock.interval = 12000; if (overToast.hovered) clock.stop(); else clock.restart() }
        parent: pasting.opened ? Overlay.overlay : page
        // It keeps to the pyramid's side: it never covers the kinds.
        readonly property real room: corner ? wardrobe.x + wardrobe.width - free + 24 : !pasting.opened && page.ready ? wardrobe.x : page.width
        // What is said of the levels stands beside the estimated time, under the wardrobe, where it lies over nothing; while another key or
        // line has its place there, above the foot and what is noted there. Where all of it is too high for the corner, it is said in fewer words.
        readonly property bool corner: alone && page.ready && !pasting.opened && !noted.visible && !go.visible && !keys.stops && !keys.takes
        // Its keys may stand below the words. In the corner of a wider window they stay beside them: more is said in the same height.
        readonly property bool stands: page.narrow || too && !corner
        readonly property real free: foot.x + eta.implicitWidth + 16
        readonly property real most: page.height - 12 - (wardrobe.y + wardrobe.height) - 6
        readonly property bool tooHigh: corner && brief !== "" && 18 + (whole.under ? whole.height + 6 + toastKeys.height : whole.height) > most
        FText {
            id: whole
            readonly property bool under: toast.stands && toastKeys.width > 0 && implicitWidth + 14 + toastKeys.width > toast.room - 60
            visible: false; text: toast.words; width: Math.min(implicitWidth, toast.room - 60 - (toastKeys.width > 0 && !under ? toastKeys.width + 14 : 0))
        }
        x: corner ? wardrobe.x + wardrobe.width - width : Math.round((parent ? pasting.opened ? parent.width : room : 0) / 2 - width / 2); z: 40;
        // At the foot, above the estimated time and what is noted over it, which is what a change moves: that stays in sight. Over the paste sheet, at its top.
        y: pasting.opened ? 72 : corner ? page.height - 12 - height : (alone && aside.visible && aside.height > 0 ? aside.y : foot.y) - height - 8;       // the foot is as high as its line of words above the time, where there is one
        opacity: 0; visible: opacity > 0
        width: Math.min(saying.implicitWidth + 36, room - 24); height: saying.implicitHeight + 18; radius: 20; color: page.tone.toast
        function hush() { clock.stop(); fading.enabled = false; opacity = 0; fading.enabled = true }      // what it was about is taken back: gone in the same frame
        Behavior on opacity { id: fading; NumberAnimation { duration: 200 } }
        Timer { id: clock; onTriggered: toast.opacity = 0 }
        HoverHandler { id: overToast; enabled: toast.alone; onHoveredChanged: if (hovered) clock.stop(); else if (toast.opacity > 0) clock.restart() }       // it does not go while it is pointed at
        Accessible.role: Accessible.AlertMessage; Accessible.name: toast.words
        readonly property bool folded: stands && toastKeys.width > 0 && sayWords.implicitWidth + 14 + toastKeys.width > room - 60     // its keys stand below the words
        Item {
            id: saying
            anchors.centerIn: parent
            implicitWidth: toast.folded ? Math.max(sayWords.width, toastKeys.width) : sayWords.width + (toastKeys.width > 0 ? 14 + toastKeys.width : 0)
            implicitHeight: toast.folded ? sayWords.height + 6 + toastKeys.height : Math.max(sayWords.height, toastKeys.height)
            FText { id: sayWords; objectName: "accelToast"; text: toast.tooHigh ? toast.brief : toast.words; width: Math.min(implicitWidth, toast.room - 60 - (toastKeys.width > 0 && !toast.folded ? toastKeys.width + 14 : 0)); y: toast.folded ? 0 : Math.round((parent.height - height) / 2) }
            // The ground of a key goes 8 past its words on each side: 20 between two keeps them apart. Where they have no room side by side, one stands under the other.
            Grid {
                id: toastKeys
                readonly property bool apart: tooKey.visible && backKey.visible && tooKey.implicitWidth + 20 + backKey.implicitWidth > toast.room - 60
                columns: tooKey.visible && backKey.visible && !apart ? 2 : 1; spacing: 20; horizontalItemAlignment: Grid.AlignRight
                x: toast.folded ? parent.width - width : sayWords.width + 14; y: toast.folded ? parent.height - height : Math.round((parent.height - height) / 2)
                ToastKey { id: tooKey; objectName: "accelToastOthers"; visible: toast.too; text: t("Change the others too", "其他档也换"); onPressed: accel.others() }
                ToastKey { id: backKey; objectName: "accelToastUndo"; visible: toast.undo || toast.restore; text: t("Undo", "撤销"); onPressed: toast.restore ? accel.restore() : page.undo() }
            }
        }
    }

    Shortcut { sequences: [StandardKey.Undo]; enabled: page.visible && !page.renaming && !pasting.opened && !saving.opened; onActivated: page.undo() }
    Shortcut { sequences: [StandardKey.Redo]; enabled: page.visible && !page.renaming && !pasting.opened && !saving.opened; onActivated: page.redo() }
    Shortcut { sequences: [StandardKey.Paste]; enabled: page.visible && !page.renaming && !pasting.opened && !saving.opened; onActivated: page.pasted() }
    TextEdit { id: clip; visible: false }       // what is on the clipboard: a code goes to its sheet, an address to the field for one
    function pasted() {
        clip.clear(); clip.paste()
        var text = clip.text.trim(); clip.clear()
        if (view.links === true && !/^fv-/i.test(text) && /^[^\s\/]+\/\S+$/.test(text)) { if (placing) return; address.text = text; address.forceActiveFocus(); toFound.restart(); accel.closeLink() }
        else { pasting.open(); code.paste() }
    }
}
