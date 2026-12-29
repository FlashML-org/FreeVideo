import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// What makes videos on this computer, as pieces one can change: the pyramid is what is on, the wardrobe at the top right what may
// be put on in the chosen kind. Every rule comes from the engine (backend `accel`, launcher_accel.py): this page shows its rows
// and says its codes in words. A piece or a model is never named here.
Item {
    id: page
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
    property bool installed: true               // false: there is no FreeVideo to change yet
    readonly property bool making: ready && view.making === true
    property bool calm: false
    signal installAsked()
    signal foldersAsked()

    // ---- the kinds, in the order they are drawn --------------------------------------------------------------
    readonly property var kindWords: ({model: t("Model", "模型"), precision: t("Precision", "精度"), attention_global: t("Attention", "注意力"),
                                       sampler: t("Steps", "步数"), step_cache: t("Cache", "缓存")})
    readonly property var kindOrder: ["model", "precision", "attention_global", "sampler", "step_cache"]
    readonly property var kinds: (ready ? view.groups : []).map(function(group) { return Object.assign({id: group.slots[0]}, group) })
        .filter(function(group) { return kindWords[group.id] !== undefined })
        .sort(function(a, b) { return kindOrder.indexOf(a.id) - kindOrder.indexOf(b.id) })
    // Every kind keeps its tab: what the chosen model has no place for is greyed there, and no tab moves.
    readonly property var tabKinds: !kinds.length ? [] : kindOrder.map(function(id) { for (var i = 0; i < kinds.length; i++) if (kinds[i].id === id) return {id: id, there: true}; return {id: id, there: false} })
    onKindsChanged: if (kinds.length && !kindOf(tab)) choose("sampler")
    function kindOf(slot) { for (var i = 0; i < kinds.length; i++) if (kinds[i].slots.indexOf(slot) >= 0) return kinds[i]; return null }
    property string tab: "attention_global"
    property string at: ""
    readonly property var kind: kindOf(tab)

    // ---- the layers ------------------------------------------------------------------------------------------
    readonly property var layers: {
        if (!ready) return []
        var seen = {}, rows = view.layers.map(function(row) {
            seen[row.id] = (seen[row.id] || 0) + 1
            var kind = kindOf(row.slots[0])
            return Object.assign({key: row.id + (seen[row.id] > 1 ? "#" + seen[row.id] : ""), kind: kind ? kind.id : "", title: page.small ? shortOf(row) : titleOf(row), note: placeOf(row), busy: busyOf(row), lost: isLost(row.id)}, row)
        })
        function rank(row) { var i = kindOrder.indexOf(row.kind); return i < 0 ? kindOrder.length : i }
        rows.sort(function(a, b) { return rank(a) - rank(b) })
        return rows
    }
    readonly property var chosen: { for (var i = 0; i < layers.length; i++) if (layers[i].key === at) return layers[i]; return null }
    function isLost(id) { return ready && !!view.lost && view.lost.indexOf(id) >= 0 }      // a file of this computer that is not there any more
    function layerOf(id) { for (var i = 0; i < layers.length; i++) if (layers[i].id === id) return layers[i]; return null }
    onLayersChanged: if (!chosen || chosen.kind !== tab) choose(tab)
    // What the choices depend on. How far a download is changes none of them, so they are not asked for every second of one.
    readonly property string subject: !ready ? "" : JSON.stringify([view.layers.map(function(row) { return Object.assign({}, row, {bytes: row.bytes > 0}) }), view.estimate, view.ask, view.known, view.added, view.lost, view.checking, view.measured, loading ? loading.state : ""])
    onSubjectChanged: fetch()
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
    function twice(row) { return setting(row, "two_pass") === true && !onePass(row) }
    function stepsOf(row) {
        var first = setting(row, "steps")
        if (first === undefined) return ""
        return twice(row) ? t("{a} + {b} steps", "{a} + {b} 步", {a: first, b: setting(row, "refine_steps")}) : t("{a} steps", "{a} 步", {a: first})
    }
    function shortOf(row) {
        var first = setting(row, "steps")
        return (row.name || "") + (first === undefined ? "" : " " + (twice(row) ? first + " + " + setting(row, "refine_steps") : first))
    }
    function titleOf(row) { var steps = stepsOf(row); return (row.name || t("Unknown", "认不出的配件")) + (steps ? " " + steps : "") }
    function placeOf(row) {
        if (row.places.length < 2 || row.slots.length === row.places.length) return ""
        return row.slots[0] === "attention_window" ? t("Local", "局部") : row.slots[0] === "attention_global" ? t("Global", "全局") : ""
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
        case "scheme.model.h3": return t("The original, unchanged", "官方原版，没有改过")
        case "scheme.precision.int8": return timed ? t("Works on every card", "所有显卡可用") : t("Fast, works on every card", "快，所有显卡可用")
        case "scheme.precision.fp8": return t("Close to full precision", "接近原始精度")
        case "scheme.precision.bf16": return t("Full precision, steadiest picture", "原始精度，画面最稳")
        case "scheme.attention.sage2": return timed ? "" : t("The fastest", "最快")
        case "scheme.attention.torch-flash": return timed ? t("Works almost everywhere", "兼容性最好") : t("Works almost everywhere, a little slower", "兼容性最好，慢一些")
        case "scheme.attention.sparse": return t("Only works on videos of 9–10 s with a second pass", "只对 9–10 秒、打开二采的视频起作用")
        case "scheme.attention.cudnn": return t("Comes with NVIDIA cards", "N 卡自带")
        case "scheme.attention.fa2": case "scheme.attention.fa4": return t("Closest to the original picture", "画面最接近原版")
        // Nothing is said of how a maker's steps look: that is for the films to show.
        case "scheme.sampler.plain": case "scheme.sampler.h3-plain": return t("Without acceleration", "不加速")
        case "scheme.added": return t("Added by you", "自己添加的")
        case "scheme.step_cache.easycache-av": return t("Takes almost no memory", "几乎不占内存")
        case "scheme.step_cache.fbcache": return t("Works out a little, then decides what to skip", "先算一段再定跳不跳")
        }
        return ""
    }
    readonly property var model: { for (var i = 0; i < layers.length; i++) if (layers[i].kind === "model") return layers[i]; return null }
    // The one line about the chosen piece, below the list: a way of sampling is made for one model, which comes with it.
    function sayOf(row) {
        var own = lineOf(row.line)
        if (row.kind !== "sampler" || !model || !model.name) return own
        var with_ = !small && fetched(model.bytes) > 0 ? t("Uses the {model} model, downloaded with it", "和 {model} 模型一起用，会一起下载", {model: model.name}) : t("Uses the {model} model", "和 {model} 模型一起用", {model: model.name})
        return [own, with_].filter(Boolean).join(" · ")
    }
    // What choosing it fetches, the model it needs with it: the newer figures are the pyramid's. What is made here from files of
    // this computer counts as a byte short until then (model_providers.Beside): no size is said of that, and it is not a download.
    function fetched(bytes) { return bytes < 8 ? 0 : bytes }
    function toFetch(row) {
        var on = layerOf(row.id)
        return fetched(on ? on.bytes : row.bytes) + (tab === "sampler" && !row.with_model && model ? fetched(model.bytes) : 0)
    }
    function why(code) {
        switch (code) {
        case "kernel": return t("Not available on this computer", "这台电脑没有")
        case "machine": return t("Not for this graphics card", "这张显卡无法使用")
        case "not_installed": return t("Cannot be changed yet", "暂时还不能更换")
        case "card_50": return t("Needs a GeForce RTX 50 series card", "需要 50 系显卡")
        case "not_offered": return t("Cannot be installed yet", "暂时还不能安装")
        case "needs": return t("Does not go with this set", "和这一套配不上")
        }
        return t("Not available", "无法使用")
    }
    // What a link holds, and why a file of it cannot be used or a link could not be read.
    function newerWords(n) {
        return n === 1 ? t("1 piece needs a newer FreeVideo and was left out", "1 件需要更新 FreeVideo 才能用，没有带上")
                       : t("{n} pieces need a newer FreeVideo and were left out", "{n} 件需要更新 FreeVideo 才能用，没有带上", {n: n})
    }
    function siteOf(host) { return host === "modelscope" ? t("ModelScope", "魔搭") : "Hugging Face" }
    function linkWhy(code) {
        switch (code) {
        case "gone": return t("The file is no longer there", "找不到这个文件")
        case "disk_space": return t("Not enough disk space to add it", "磁盘空间不够，未能添加")
        case "not_writable": return t("The LoRA folder cannot be written to", "LoRA 文件夹不能写入")
        case "changed": return t("The file was just changed. Choose it again", "文件刚刚改过，请重新选择")
        case "no_folder": return t("The LoRA folder cannot be found", "找不到 LoRA 文件夹")
        case "unreadable": case "incomplete": return t("This file could not be read", "这个文件读取不了")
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
        case "server": case "certificate": case "busy": case "failed": case "redirects": case "too_much": return t("The link could not be read from the site", "未能从网站读取这个链接")
        }
        return t("Does not fit the present model", "和现在的模型对不上")
    }
    // Only a link is asked for again: a file of this computer has no address here, and is chosen again with its key.
    readonly property bool linkAgain: !!link && link.state === "failed" && !!link.address && ["unreachable", "connection", "server", "certificate", "busy", "failed"].indexOf(link.reason) >= 0
    function together(names) { return names.length === 2 ? t("{a} and {b}", "{a}、{b}", {a: names[0], b: names[1]}) : names.join(t(", ", "、")) }
    function whyNot(row) {
        if (row.why === "against") return t("Not together with {piece}", "不能和 {piece} 一起用", {piece: row.against})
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
    // Beside others with other steps, how long a video takes with it says more than by how much it is faster: by this computer's own videos made with it, else nothing.
    function lasts(row) {
        if (!view.measured || row.seconds === undefined || row.seconds === null) return ""
        var time = span(Math.max(1, row.seconds))
        return row.sure === true ? time : t("about {time}", "约 {time}", {time: time})
    }
    function apart(row) {
        if (row.delta == null || !view.measured) return ""
        var by = Math.abs(row.delta) < 1 ? "" : span(Math.abs(row.delta))
        // As fast as the present set only where videos made here with either say so: nothing is said of what was worked out.
        if (!by) return row.sure === true && view.sure === true ? t("Same speed", "一样快") : ""
        return row.delta < 0 ? t("{time} faster", "快 {time}", {time: by}) : t("{time} slower", "慢 {time}", {time: by})
    }
    function sayItem(item) {
        var name = item.name || "", other = item.other_name || ""
        switch (item.code) {
        case "replaced": if (item.slot === "step_cache") return t("{new} takes the place of {old}: both skip steps, only one can be used", "{new} 换下 {old}：都是跳步，只能用一个", {"new": other, old: name})
            return t("{new} takes the place of {old}", "{new} 换下 {old}", {"new": other, old: name})
        case "came_along": return t("{piece} comes with {cause}", "{piece} 跟着 {cause} 一起换上", {piece: name, cause: other})
        case "went_along": if (item.instead) return t("{cause} cannot be used with {piece}. Switched to {new}", "{cause} 不能和 {piece} 一起用，已换成 {new}", {piece: name, cause: other, "new": item.instead})
            return t("{piece} does not go with {cause} and was taken off", "{piece} 和 {cause} 不能一起用，已拿掉", {piece: name, cause: other})
        case "against": return t("Not together with {piece}", "不能和 {piece} 一起用", {piece: name})
        case "changed": return t("{piece} was set to match {cause}", "{piece} 按 {cause} 调好了", {piece: name, cause: other})
        case "placed": return item.slot === "attention_window" ? t("{piece} is used for Local; Global still uses {other}.", "{piece} 用在局部，全局仍用 {other}。", {piece: name, other: other})
            : t("{piece} is used for Global; Local still uses {other}.", "{piece} 用在全局，局部仍用 {other}。", {piece: name, other: other})
        case "required": return t("One of these has to stay. Choose another to replace it", "这一类要留一件，点别的就会替换")
        case "taken": return t("{piece} was taken off", "已拿掉 {piece}", {piece: name})
        case "dropped": return t("Taken off the list", "已从列表移除")
        case "added": return t("{piece} was added", "已添加 {piece}", {piece: name})
        case "added_in_use": return t("It is in use or in a saved set. Change that first", "正在使用，或在存下的一套里，先换掉再移除")
        case "code_worn": return name ? t("\"{name}\" is on the page", "已换上“{name}”", {name: name}) : t("The set from this code is on the page", "已换上这个分享码")
        case "some_worn": return item.n === 1 ? t("One piece is on the page", "已换上 1 件") : t("{n} pieces are on the page", "已换上 {n} 件", {n: item.n})
        case "code_bad": return t("This share code is not complete. Copy the whole code again", "这个分享码不完整，请重新复制整个码")
        case "code_long": return t("This is not a FreeVideo code", "这不是 FreeVideo 的分享码")
        case "code_newer": return t("This code was made by a newer FreeVideo", "这个码来自更新的 FreeVideo")
        case "not_saved": return t("Could not be saved. Check the free disk space", "没有保存，请检查磁盘空间")
        case "sets_full": return t("Up to {n} sets can be saved. Delete one to save another.", "最多保存 {n} 套。删除一套后可以继续保存。", {n: item.most})
        case "left_newer": return newerWords(item.n)
        case "set_dropped": return t("The chosen acceleration failed twice in a row. The recommended set is in use again.", "所选的加速连续两次没有成功，已换回推荐的一套。")
        case "not_started": return t("The download did not start", "下载未能开始")
        }
        return why(item.why || item.code)
    }

    // ---- what the wardrobe shows -------------------------------------------------------------------------------
    property var lists: ({})
    function fetch() { if (ready && kind) accel.options(kind.id, false, spot ? [spot] : []) }
    // A way of working this computer has not got is no choice; one its card cannot run is shown last, and says so.
    function rowsOf(kind) { var rows = (lists[kind] || []).filter(function(row) { return row.why !== "kernel" || row.here.length }); return rows.filter(function(row) { return row.can || row.here.length }).concat(rows.filter(function(row) { return !row.can && !row.here.length })) }
    Connections {
        target: accel
        function onOptionsReady(slot, list) { var next = Object.assign({}, page.lists); next[slot] = list; page.lists = next }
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
        if (view.said.serial !== heard) {
            var first = heard < 0; heard = view.said.serial
            if (!first && pasting.opened && view.said.items.length && view.said.items[0].code.indexOf("code_") === 0) pasting.wrong = sayItem(view.said.items[0])
            else if (!first && view.said.items.length) {
                var code = view.said.items[0].code, whole = code === "added" || code === "dropped"      // these take the list along
                toast.say(view.said.items.map(sayItem).filter(function(text, i, all) { return all.indexOf(text) === i }).slice(0, 2).join(t("; ", "；")), !whole && view.can_undo && !code.match(/^(code_(?!worn)|not_|required|added_in_use|set_)/), whole)
            } else if (!first) toast.opacity = 0          // something else was done: what was said of the change before is over
        }
        if (pasting.opened && pasting.hurried && view.code && !view.code.waits) pasting.wear(view.code)
        if (naming !== null && view.sets.length > naming.count) { renaming = view.sets[view.sets.length - 1].id; naming = null }
        if (couldRestore && !view.can_restore && toast.restore) toast.opacity = 0      // the set is back: nothing is left to undo there
        couldRestore = view.can_restore
        var now = view.apply.state
        if (stateBefore && stateBefore !== "same" && now === "same" && asked) { asked = false; toast.say(view.queued ? t("Changed. Videos already waiting stay as they are.", "已更换。已排队的视频不变。") : t("Changed", "已更换")) }
        stateBefore = now
    }
    property string stateBefore: ""
    property bool asked: false
    property bool couldRestore: false

    onVisibleChanged: visible ? accel.open() : accel.close()
    Component.onCompleted: if (visible) accel.open()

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
            stage.drag = null
            if (!drag.has && drag.inside) page.putOn(drag.key)
            else if (drag.has && !drag.inside) page.takeOff(drag.key)
            return true
        }
        function cancel() { held = null; stage.drag = null }
    }
    function putOn(id) { at = id; if (spot) accel.put(spot, id, [spot]); else accel.put(tab, id) }
    function takeOff(key) { for (var i = 0; i < layers.length; i++) if (layers[i].key === key) { accel.take(layers[i].slots[0], layers[i].id); return } }

    // ---- the page ----------------------------------------------------------------------------------------------
    // Its own colours beside the launcher's: the launcher follows a light system, and so does this page.
    readonly property var tone: theme.lite ? ({
        bright: "#1d1d1f", quiet: "#636368", faint: "#636368", off: "#6b6b70", soft: "#48484d", plain: "#1d1d1f", name: "#55555a", ground: "#f2f2f1",
        key: "#e6e5e1", keyIn: "#fbfbfa", keyOver: "#dcdbd6", over: "#e6e5e1", goOff: "#dcdbd6", goOver: "#2a78ea", goInk: "#ffffff", line: "#c3c2bc", well: "#fbfbfa", wellUp: "#ecebe8",
        wellOn: "#dfe9f8", worn: "#1d1d1f", wornInk: "#ffffff", entryOver: "#ecebe8", sheet: "#fdfdfc", sheetEdge: "#dddcd7", tabs: "#ecebe8",
        tabOn: "#ffffff", field: "#f5f4f2", fieldEdge: "#dddcd7", mark: "#e6e5e1", markOver: "#dad9d4", waits: "#e6e5e1", load: "#d5e2f6",
        loaded: "#9dbff0", choice: "#ecebe8", choiceOver: "#dfded9", veil: "#661d1d1f", good: "#17734f", used: "#17734f", list: "#f3f2ef", listOver: "#e9e8e4",
        listLine: "#dddcd7", toast: "#ffffff", pieceOn: "#e3edfa", pieceOver: "#e3e2dd", take: "#ffffff", takeOver: "#c43a4a", edge: "#a3a3a8",
        wire: "#8a8a90", stepWell: "#ffffff", wellOver: "#f2f6fc"
    }) : ({
        bright: "#ffffff", quiet: "#a3aebc", faint: "#7b8796", off: "#828994", soft: "#c4d4e6", plain: "#dbe3ec", name: "#c5ced9", ground: "#18212c",
        key: "#1a232f", keyIn: "#1a232f", keyOver: "#243040", over: "#1c2531", goOff: "#2a394c", goOver: "#8cc6ff", goInk: "#0b1622", line: "#3a4a5e", well: "#243142", wellUp: "#243142",
        wellOn: "#33445a", worn: "#ffffff", wornInk: "#10161f", entryOver: "#2a3645", sheet: "#1d2632", sheetEdge: "#2a3748", tabs: "#0f1620",
        tabOn: "#2a394c", field: "#111923", fieldEdge: "#263344", mark: "#243142", markOver: "#2f4057", waits: "#1d2632", load: "#24344a",
        loaded: "#3a6ea5", choice: "#263140", choiceOver: "#2f3c4e", veil: "#b8070a0f", good: "#72dcaa", used: "#76d9b3", list: "#19212c", listOver: "#212c3a",
        listLine: "#273240", toast: "#263241", pieceOn: "#203850", pieceOver: "#2c3849", take: "#0f1a27", takeOver: "#ff6b7a", edge: "#7b8796",
        wire: "#5b6c80", stepWell: "#0f1620", wellOver: "#1a2636"
    })
    readonly property color cardInk: theme.raised         // a small key of the launcher; under the pointer one step brighter
    readonly property color quietInk: page.tone.quiet
    readonly property color faintInk: page.tone.faint
    readonly property color offInk: page.tone.off            // all words of a piece that cannot be chosen: its reason reads as well as its name
    readonly property var sets: ready ? view.sets : []
    readonly property var editing: { for (var i = 0; ready && i < sets.length; i++) if (sets[i].id === view.editing) return sets[i]; return null }
    function saveNew() { var own = page.sets.filter(function(row) { return row.own }).length; page.naming = {count: page.sets.length}; accel.save(t("Mine {n}", "我的 {n}", {n: own + 1})) }
    readonly property var apply: ready ? view.apply : ({state: "", bytes: 0})
    property var naming: null
    property string renaming: ""
    readonly property var setWords: ({light: t("Recommended · Light", "推荐 · 轻量"), fast: t("Faster", "更快"), original: t("Original", "原版")})
    function nameOfSet(row) { return setWords[row.id] || row.name || "" }

    component RoundKey: Button {
        id: round
        property string path: ""
        property string tip: ""
        property bool filled: false
        property real mark: 18
        implicitWidth: 36; implicitHeight: 36; padding: 0; hoverEnabled: true
        opacity: enabled ? 1 : .3
        background: Rectangle { radius: height / 2; color: round.filled ? round.hovered ? page.tone.keyOver : page.tone.key : round.hovered && round.enabled ? page.tone.over : "transparent"; border.width: round.visualFocus ? 2 : 0; border.color: theme.accentHover }
        contentItem: Item { AccelGlyph { anchors.centerIn: parent; path: round.path; size: round.mark; ink: round.hovered ? page.tone.bright : page.quietInk } }
        Accessible.name: tip
        FToolTip { visible: round.hovered && round.tip !== "" && !win.dialogShown; text: round.tip }
    }
    readonly property color ground: page.tone.ground
    // A key of the list says "8 steps" where that is short enough in the page's language, else the number: its tab names what it counts.
    FontMetrics { id: stepFont; font.family: backend.fontFamily; font.pixelSize: 13; font.weight: Font.DemiBold }
    FontMetrics { id: usualFont; font.family: backend.fontFamily; font.pixelSize: 12 }
    // Where the column of steps begins: after a short name with the word for the recommended one.
    readonly property int stepsAt: small ? 88 : Math.max(143, Math.min(158, Math.ceil(usualFont.advanceWidth(t("Recommended", "推荐"))) + 64))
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
        property color ground: page.tone.key
        implicitHeight: 44; leftPadding: strong ? 26 : 18; rightPadding: leftPadding; hoverEnabled: true
        background: Rectangle {
            radius: height / 2; clip: true
            color: pill.line ? "transparent" : pill.strong ? pill.enabled ? pill.hovered ? page.tone.goOver : theme.accent : page.tone.goOff : pill.hovered ? page.tone.keyOver : pill.ground
            border.width: pill.visualFocus ? 2 : pill.line ? 1 : 0; border.color: pill.visualFocus ? theme.accentHover : page.tone.line
        }
        contentItem: FText { text: pill.text; wrapMode: Text.NoWrap; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
            font.pixelSize: 15; font.weight: pill.strong ? Font.Bold : Font.Normal; color: pill.strong && !pill.line && pill.enabled ? page.tone.goInk : pill.enabled ? theme.text : page.quietInk }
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
        property string shown: String(value)
        property string what: ""
        property bool compact: false
        property color ground: page.tone.well
        // Its number can be typed as well: a click on it opens the field, and every way out of the field but Escape takes what is there.
        property bool typed: false
        property bool typing: false
        property int given: -1          // typed just now, until the page has it: − and + go on from there
        readonly property int now: given < 0 ? value : given
        // What the field says as it is typed: null while it is no number.
        readonly property var written: { var n = parseFloat(field.text.replace(",", ".")); return typing && field.text.trim() !== "" && isFinite(n) ? Math.round(n) : null }
        signal wanted(int value)
        signal brought(string end)      // "low" or "high": what was typed lay beyond it
        onValueChanged: given = -1
        function finish(keep) {
            if (!typing) return
            var n = written
            typing = false
            if (!keep || n === null) return
            given = Math.max(low, Math.min(high, n))
            if (given !== n) brought(n > high ? "high" : "low")
            if (given !== value) wanted(given)
            else given = -1
        }
        implicitWidth: row.implicitWidth; implicitHeight: compact ? 32 : 36; radius: 18; color: ground
        Row {
            id: row
            RoundKey { implicitWidth: stepper.compact ? 30 : 36; implicitHeight: stepper.height; objectName: stepper.objectName + "Less"; path: "M6 12h12"; enabled: stepper.value > stepper.low; Accessible.name: stepper.what + " −"; onClicked: { stepper.finish(true); if (stepper.now > stepper.low) stepper.wanted(stepper.now - 1) } }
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
                            objectName: stepper.objectName + "Field"; anchors.verticalCenter: parent.verticalCenter; maximumLength: 7; selectByMouse: true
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
            RoundKey { implicitWidth: stepper.compact ? 30 : 36; implicitHeight: stepper.height; objectName: stepper.objectName + "More"; path: "M12 6v12M6 12h12"; enabled: stepper.value < stepper.high; Accessible.name: stepper.what + " +"; onClicked: { stepper.finish(true); if (stepper.now < stepper.high) stepper.wanted(stepper.now + 1) } }
        }
    }
    component Choices: Rectangle {
        id: choices
        property var rows: []           // [{id, text, tip}]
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
                    implicitHeight: 30; leftPadding: page.small ? 7 : 12; rightPadding: leftPadding; hoverEnabled: true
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

    // The sets, and undo and more.
    RowLayout {
        id: head
        anchors.left: parent.left; anchors.leftMargin: page.small ? 20 : 36; anchors.right: wardrobe.left; anchors.rightMargin: 20
        anchors.top: parent.top; anchors.topMargin: 24; spacing: 4; height: 36
        Flickable {
            id: shelf
            Layout.fillWidth: true; Layout.preferredHeight: 42; Layout.leftMargin: -3; Layout.rightMargin: 8; contentWidth: strip.implicitWidth + 6; clip: true
            boundsBehavior: Flickable.StopAtBounds; interactive: contentWidth > width
            function show(item) { if (!item || width <= 0) return; var from = item.x + strip.x - 28, to = from + item.width + 56; contentX = Math.max(0, Math.min(contentWidth - width, from < contentX ? from : to > contentX + width ? to - width : contentX)) }
            WheelHandler { acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad; enabled: shelf.interactive
                onWheel: function(event) { var by = event.angleDelta.y || event.angleDelta.x; shelf.contentX = Math.max(0, Math.min(shelf.contentWidth - shelf.width, shelf.contentX - by / 2)) } }
            Fade { parent: shelf; anchors.left: parent.left; visible: shelf.contentX > 1; from: page.ground; to: Qt.alpha(page.ground, 0) }
            Fade { parent: shelf; anchors.right: parent.right; visible: shelf.contentX < shelf.contentWidth - shelf.width - 1; from: Qt.alpha(page.ground, 0); to: page.ground }
            Row {
                id: strip
                x: 3; y: 3; spacing: 4
                Repeater {
                    model: page.sets.length
                    Button {
                        id: one
                        required property int index
                        readonly property var modelData: page.sets[index] || ({id: "", name: "", own: false, can: false, current: false})
                        readonly property bool edited: modelData.id !== "" && page.editing !== null && page.editing.id === modelData.id     // what is on the page began as this one
                        readonly property bool typing: modelData.id !== "" && page.renaming === modelData.id
                        readonly property bool worn: modelData.current && !page.toCome         // one that waits for a video to end is outlined, not filled
                        objectName: "accelSet_" + modelData.id
                        readonly property int side: page.small ? 12 : 16
                        // In the smallest window a name that leaves the others no room is its first word: "Recommended".
                        TextMetrics { id: whole; font.family: shownName.font.family; font.pixelSize: 15; font.weight: Font.DemiBold; text: page.nameOfSet(one.modelData) }
                        readonly property bool brief: page.small && !modelData.own && whole.width + 2 * side > shelf.width * .7 && whole.text.indexOf(" · ") > 0
                        // The ones that come with FreeVideo show their whole name; one of the person's own may be of any length.
                        implicitWidth: (modelData.own ? Math.min(shownName.implicitWidth, 180) : shownName.implicitWidth) + 2 * side; implicitHeight: 36; leftPadding: side; rightPadding: side; hoverEnabled: true
                        readonly property bool can: modelData.can      // one that cannot be had says why; it stays under the pointer
                        readonly property string reason: can ? "" : page.whyNot(modelData)
                        readonly property bool shownHere: modelData.current || edited || typing      // brought into sight when it is the one
                        onShownHereChanged: if (shownHere) Qt.callLater(shelf.show, one)
                        background: Rectangle { radius: 18; color: one.worn ? page.tone.worn : "transparent"; border.width: one.visualFocus ? 2 : one.edited || one.modelData.current && !one.worn ? 1.5 : 0; border.color: one.visualFocus ? theme.accentHover : page.tone.bright }
                        contentItem: FText {
                            id: shownName
                            text: one.typing ? typed.text : one.brief ? whole.text.split(" · ")[0] : whole.text; wrapMode: Text.NoWrap; elide: Text.ElideRight; verticalAlignment: Text.AlignVCenter
                            opacity: one.typing ? 0 : 1; font.pixelSize: 15; font.weight: one.modelData.current ? Font.DemiBold : Font.Normal
                            color: one.worn ? page.tone.wornInk : !one.can ? page.faintInk : one.hovered || one.edited || one.modelData.current ? page.tone.bright : page.quietInk
                        }
                        Accessible.role: Accessible.RadioButton; Accessible.checked: modelData.current; Accessible.name: page.nameOfSet(modelData); Accessible.description: reason
                        onClicked: if (can) accel.wear(modelData.id)
                        onDoubleClicked: if (modelData.own) page.renaming = modelData.id
                        Keys.onPressed: function(event) { if (event.key === Qt.Key_F2 && one.modelData.own) { page.renaming = one.modelData.id; event.accepted = true } }
                        FToolTip { visible: (one.hovered || one.visualFocus && !one.can) && !win.dialogShown && text !== ""; text: one.reason || (shownName.truncated || one.brief ? page.nameOfSet(one.modelData) : "") }
                        TextInput {
                            id: typed
                            anchors.fill: parent; anchors.leftMargin: one.side; anchors.rightMargin: 10; verticalAlignment: TextInput.AlignVCenter; clip: true
                            visible: one.typing; maximumLength: 40; selectByMouse: true; font.family: backend.fontFamily; font.pixelSize: 15; font.weight: Font.DemiBold
                            color: one.worn ? page.tone.wornInk : page.tone.bright; selectionColor: theme.accent
                            function begin() { text = one.modelData.name; forceActiveFocus(); selectAll() }
                            onVisibleChanged: if (visible) begin()
                            Component.onCompleted: if (visible) begin()
                            function finish(keep) { if (page.renaming !== one.modelData.id) return; page.renaming = ""; if (keep && text.trim() !== one.modelData.name) accel.rename(one.modelData.id, text) }
                            onAccepted: finish(true)
                            onActiveFocusChanged: if (!activeFocus) finish(true)
                            Keys.onEscapePressed: finish(false)
                            Accessible.name: t("Name of this set", "这一套的名字")
                        }
                    }
                }
                Button {
                    id: keep
                    objectName: "accelSave"
                    readonly property bool renews: page.editing !== null
                    // Where the names leave no room for it in words it is the sign alone: they are not pushed out of sight.
                    FontMetrics { id: saveRuler; font.family: backend.fontFamily; font.pixelSize: 15; font.weight: Font.DemiBold }
                    readonly property bool brief: page.small || !renews && x + saveRuler.advanceWidth(t("Save this set", "存下这一套")) + 60 > shelf.width
                    readonly property string words: renews ? page.small ? t("Update", "更新") : t("Update this set", "更新这一套") : t("Save this set", "存下这一套")
                    Accessible.name: renews ? t("Update this set", "更新这一套") : words
                    FToolTip { visible: keep.brief && (keep.hovered || keep.visualFocus) && !win.dialogShown; text: keep.Accessible.name }
                    visible: page.ready && !page.sets.some(function(row) { return row.current })
                    onVisibleChanged: if (visible) Qt.callLater(shelf.show, keep)
                    implicitHeight: brief ? 32 : 36; leftPadding: renews ? 14 : brief ? 8 : 14; rightPadding: renews ? 14 : brief ? 9 : 16; hoverEnabled: true
                    background: Rectangle { radius: 18; color: Qt.alpha(theme.accent, keep.hovered ? .2 : .12); border.width: keep.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: Row { spacing: 6
                        AccelGlyph { visible: !keep.renews; path: "M12 5v14M5 12h14"; ink: theme.accent; size: 15; anchors.verticalCenter: parent.verticalCenter }
                        FText { objectName: "accelSaveWords"; visible: !keep.brief || keep.renews; text: keep.words; wrapMode: Text.NoWrap; color: theme.accent; font.pixelSize: 15; font.weight: Font.DemiBold; anchors.verticalCenter: parent.verticalCenter } }
                    onClicked: {
                        if (!renews) return page.saveNew()
                        var name = page.nameOfSet(page.editing)
                        accel.update(page.editing.id); toast.say(t("Updated \"{name}\"", "已更新“{name}”", {name: name}), false, true)
                    }
                }
            }
        }
        RoundKey { objectName: "accelUndo"; visible: !page.small; path: "M8 5 4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-3"; tip: t("Undo", "撤销"); enabled: page.ready && page.view.can_undo; onClicked: accel.undo() }
        RoundKey { id: more; objectName: "accelMore"; path: "M5 12h.01M12 12h.01M19 12h.01"; tip: menu.opened ? "" : t("More", "更多"); Accessible.name: t("More", "更多"); onClicked: menu.opened ? menu.close() : menu.open() }
    }

    component Row1: Button {
        id: entry
        property string path: ""
        implicitHeight: 40; leftPadding: 14; rightPadding: 14; hoverEnabled: true; width: parent ? parent.width : implicitWidth
        background: Rectangle { radius: 12; color: entry.hovered || entry.visualFocus ? page.tone.entryOver : "transparent" }
        contentItem: Row { spacing: 12
            AccelGlyph { path: entry.path; ink: page.quietInk; anchors.verticalCenter: parent.verticalCenter }
            FText { text: entry.text; wrapMode: Text.NoWrap; anchors.verticalCenter: parent.verticalCenter } }
        Accessible.role: Accessible.MenuItem
    }
    readonly property var own: { for (var i = 0; i < sets.length; i++) if (sets[i].own && sets[i].current) return sets[i]; return null }
    Popup {
        id: menu
        objectName: "accelMenu"
        parent: more; x: more.width - width; y: more.height + 6; padding: 6; focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        background: Sheet { }
        contentItem: Column {
            width: Math.max(180, share.implicitWidth, paste.implicitWidth, name.visible ? Math.max(name.implicitWidth, bare.implicitWidth) : 0, another.visible ? another.implicitWidth : 0)
            Row1 { visible: page.small; enabled: page.ready && page.view.can_undo; opacity: enabled ? 1 : .4; path: "M8 5 4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-3"; text: t("Undo", "撤销"); onClicked: { menu.close(); accel.undo() } }
            Row1 { id: another; objectName: "accelSaveNew"; visible: page.editing !== null; path: "M12 5v14M5 12h14"; text: t("Save as a new set", "存成新的一套"); onClicked: { menu.close(); page.saveNew() } }
            Row1 { id: share; objectName: "accelShare"; path: "M12 15V4m-4 4 4-4 4 4M5 13v6h14v-6"; text: t("Share this set", "分享这一套"); onClicked: { menu.close(); accel.makeCode(page.own ? page.own.id : "", true) } }
            Row1 { id: bare; objectName: "accelShareBare"; visible: !!page.own; path: share.path; text: t("Share without the name", "分享，不带名字"); onClicked: { menu.close(); accel.makeCode(page.own.id, false) } }
            Row1 { id: paste; objectName: "accelPaste"; path: "M9 4h6v3H9zM9 5.5H6V20h12V5.5h-3M9 12h6M9 16h4"; text: t("Paste a share code", "粘贴分享码"); onClicked: { menu.close(); pasting.open() } }
            Row1 { id: name; visible: !!page.own; path: "M4 20h4L19 9l-4-4L4 16z"; text: t("Rename", "改名"); onClicked: { menu.close(); page.renaming = page.own.id } }
            Row1 { visible: !!page.own; path: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"; text: t("Delete", "删除"); onClicked: { menu.close(); accel.remove(page.own.id); toast.say(t("Deleted", "已删除"), false, true) } }
        }
    }

    AccelStage {
        id: stage
        objectName: "accelStage"
        anchors.left: parent.left; anchors.leftMargin: page.small ? 12 : 36; anchors.right: wardrobe.left
        anchors.top: head.bottom; anchors.bottom: foot.top
        layers: page.layers; at: page.at; small: page.small; calm: page.calm; tone: page.tone
        onPicked: function(key) { page.pick(key) }
        onRemoveAsked: function(key) { page.takeOff(key) }
    }
    // Said once: until it is closed, or something was changed.
    Rectangle {
        id: hint
        objectName: "accelHint"
        visible: page.ready && page.view.hint === true && page.view.state !== "cannot_run"
        anchors.left: parent.left; anchors.leftMargin: page.small ? 20 : 36; anchors.bottom: foot.top; anchors.bottomMargin: 14
        width: Math.min(told.implicitWidth, wardrobe.x - x - 12); height: Math.max(36, told.implicitHeight); radius: Math.min(18, height / 2); color: page.tone.key
        Row {
            id: told
            leftPadding: page.small ? 12 : 14; rightPadding: page.small ? 0 : 4; spacing: page.small ? 6 : 10
            AccelGlyph { path: "M9 11V5.5a1.5 1.5 0 0 1 3 0V11m0-1a1.5 1.5 0 0 1 3 0v1.5a1.5 1.5 0 0 1 3 0V16a5 5 0 0 1-5 5h-1.5a5 5 0 0 1-4-2L5 15.5a1.4 1.4 0 0 1 2.2-1.7L9 15.5z"; ink: page.quietInk; anchors.verticalCenter: parent.verticalCenter }
            FText { id: hintWords; width: Math.min(implicitWidth, wardrobe.x - hint.x - 12 - (page.small ? 78 : 92)); anchors.verticalCenter: parent.verticalCenter; topPadding: 6; bottomPadding: 6; font.pixelSize: 13; color: page.quietInk
                text: t("Click a layer and change it on the right, or just drag", "点一层，在右边换；也可以直接拖") }
            RoundKey { objectName: "accelHintClose"; mark: 14; path: "M7 7l10 10M17 7 7 17"; tip: t("Close", "关闭"); anchors.verticalCenter: parent.verticalCenter; onClicked: accel.hinted() }
        }
    }

    // ---- the wardrobe ------------------------------------------------------------------------------------------
    Rectangle {
        id: wardrobe
        objectName: "accelWardrobe"
        width: page.small ? 250 : 352; radius: 20; color: theme.surface; border.color: theme.border; visible: page.ready
        anchors.right: parent.right; anchors.rightMargin: 20; anchors.top: parent.top; anchors.topMargin: 20
        height: foot.y - 20         // as high as the page allows: what stands at its foot does not move from one kind to another
        // What belongs to the chosen piece, and the field for a link, stay in sight under a long list, which keeps the height of two of its rows, in a small window of three.
        readonly property real free: height - tabs.height - 28
        readonly property real under: Math.min(below.implicitHeight, Math.max(100, free - 8 - Math.min(inside.implicitHeight, page.small ? 154 : 122)))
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
                        readonly property var modelData: page.tabKinds[index] || ({id: "", there: false})
                        readonly property bool on: modelData.id === page.tab
                        objectName: "accelTab_" + modelData.id
                        implicitHeight: 38; padding: 0; hoverEnabled: true
                        width: tabRow.oneLine ? (tabRow.wide[index] || 0) + tabRow.spare : Math.floor(tabRow.width / 3)
                        background: Rectangle { radius: 11; color: tabKey.on ? page.tone.tabOn : "transparent"; border.width: tabKey.visualFocus ? 2 : 0; border.color: theme.accentHover }
                        contentItem: FText { text: page.kindWords[tabKey.modelData.id] || ""; wrapMode: Text.NoWrap; elide: Text.ElideRight; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                            font.pixelSize: 14; font.weight: tabKey.on ? Font.DemiBold : Font.Normal; color: !tabKey.modelData.there ? page.offInk : tabKey.on || tabKey.hovered ? page.tone.bright : page.quietInk }
                        readonly property string reason: modelData.there ? "" : t("Not used with this model", "这个模型用不上")
                        Accessible.role: Accessible.PageTab; Accessible.name: page.kindWords[modelData.id] || ""; Accessible.checked: on; Accessible.description: reason
                        FToolTip { visible: tabKey.reason !== "" && (tabKey.hovered || tabKey.visualFocus); text: tabKey.reason }
                        onClicked: if (modelData.there) page.choose(modelData.id)
                        function go(by) { for (var i = index + by; i >= 0 && i < page.tabKinds.length; i += by) if (page.tabKinds[i].there) { tabKeys.itemAt(i).forceActiveFocus(); page.choose(page.tabKinds[i].id); return } }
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
            anchors.margins: 10; anchors.topMargin: 8; height: wardrobe.free - wardrobe.under - 8; clip: true; contentHeight: inside.implicitHeight; boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
            ScrollBar.vertical: FScrollBar { }
            Column {
                id: inside
                width: scroll.width; spacing: 8      // no room is made for the bar only when it scrolls: other widths wrap other words, and it would never settle
                Repeater {
                    id: cards
                    readonly property var rows: page.rowsOf(page.tab)
                    readonly property var makers: page.makersOf(rows)
                    model: makers.length
                    AccelCard {
                        required property int index
                        rows: cards.makers[index] || []; host: page; width: inside.width
                    }
                }
            }
        }
        Rectangle {     // and there is more of it above
            anchors.left: scroll.left; anchors.right: scroll.right; anchors.top: scroll.top; height: page.small ? 12 : 24; visible: scroll.interactive && !scroll.atYBeginning
            gradient: Gradient { GradientStop { position: 0; color: theme.surface } GradientStop { position: 1; color: Qt.rgba(theme.surface.r, theme.surface.g, theme.surface.b, 0) } }
        }
        Rectangle {     // the list goes on below
            objectName: "accelMore"
            anchors.left: scroll.left; anchors.right: scroll.right; anchors.bottom: scroll.bottom; height: page.small ? 12 : 24; visible: scroll.interactive && !scroll.atYEnd
            gradient: Gradient { GradientStop { position: 0; color: Qt.rgba(theme.surface.r, theme.surface.g, theme.surface.b, 0) } GradientStop { position: 1; color: theme.surface } }
        }
        Flickable {
            id: lower
            anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
            anchors.margins: 10; height: wardrobe.under; clip: true; contentHeight: below.implicitHeight; boundsBehavior: Flickable.StopAtBounds; interactive: contentHeight > height
            ScrollBar.vertical: FScrollBar { }
            ColumnLayout {
                id: below
                width: lower.width; spacing: 8
                Rectangle {
                    objectName: "accelAbout"
                    Layout.fillWidth: true; implicitHeight: tune.implicitHeight + 24; radius: 14; color: page.cardInk
                    visible: tune.about !== "" || tune.rows.length > 0 || tune.placed || tune.against !== "" || tune.unfit
                    ColumnLayout {
                        id: tune
                        x: 14; y: 12; width: parent.width - 28; spacing: 8
                        // All that is said of the chosen piece stands here, once.
                        readonly property string about: page.spot !== "" || !page.chosen || page.chosen.kind !== page.tab ? "" : page.sayOf(page.chosen)
                        // Why some of the list cannot be chosen now is said once, not in each row: a small window has no room beside a name.
                        readonly property string against: { for (var i = 0; i < cards.rows.length; i++) if (cards.rows[i].why === "against") return page.whyNot(cards.rows[i]); return "" }
                        readonly property bool placed: page.places.length > 1 && cards.rows.filter(function(row) { return row.can || row.here.length > 0 }).length > 1
                        readonly property var rows: !page.chosen ? [] : page.chosen.params.filter(function(p) {
                            return p.ready && p.name !== "two_pass" && p.name !== "upscale" })
                        FText {      // one line in a small window: what does not fit is read under the pointer
                            id: says
                            objectName: "accelSays"; visible: tune.about !== ""; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk; text: tune.about
                            wrapMode: page.small ? Text.NoWrap : Text.Wrap; elide: page.small ? Text.ElideRight : Text.ElideNone
                            HoverHandler { id: overSays }
                            FToolTip { visible: overSays.hovered && says.truncated && !win.dialogShown; text: tune.about }
                        }
                        FText {
                            objectName: "accelSpotSays"; visible: tune.placed && page.spot !== ""; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk
                            text: page.spot === "attention_window" ? t("Each frame looks at the frames next to it. A choice now changes only Local.", "每一帧看前后相邻的画面。现在选的只换局部。")
                                                                   : t("Text and sound look at the whole video. A choice now changes only Global.", "文字和声音看整段视频。现在选的只换全局。")
                        }
                        // Not made for requests with references: it is used for them all the same, and what is recommended is said here.
                        readonly property bool unfit: page.tab === "sampler" && !!page.chosen && page.chosen.references === false
                        FText { objectName: "accelUnfit"; visible: tune.unfit; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk; text: t("With reference media, the default acceleration is recommended.", "带参考素材时推荐用默认方案。") }
                        FText { objectName: "accelAgainst"; visible: tune.against !== ""; Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk; text: tune.against }
                        FText {
                            objectName: "accelNoEffect"
                            readonly property var steps: { for (var i = 0; i < page.layers.length; i++) if (page.layers[i].kind === "sampler") return page.setting(page.layers[i], "steps"); return 0 }
                            Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk
                            visible: page.tab === "step_cache" && !!page.chosen && page.chosen.notes.indexOf("no_effect") >= 0
                            text: t("With {n} steps {cache} hardly ever skips one", "{n} 步时 {cache} 几乎跳不到", {n: steps, cache: page.chosen ? page.chosen.name : ""})
                        }
                        FText {
                            objectName: "accelOnePass"
                            Layout.fillWidth: true; font.pixelSize: 13; color: page.quietInk
                            visible: page.tab === "sampler" && !!page.chosen && page.onePass(page.chosen)
                            text: t("Only an 8-step first pass has a second pass", "只有一采为 8 步时才有二采")
                        }
                        Rectangle { visible: (tune.rows.length > 0 || tune.placed) && (tune.about !== "" || page.spot !== "" || tune.against !== "" || tune.unfit); Layout.fillWidth: true; implicitHeight: 1; color: page.tone.listLine }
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
                            visible: tune.rows.length > 0; Layout.fillWidth: true; rowSpacing: 4; columnSpacing: 12; uniformCellWidths: true
                            readonly property bool both: tune.rows.length === 2 && tune.rows.every(function(p) { return p.type === "int" })
                            columns: both && !page.small && Math.max(countFont.advanceWidth(t("First pass", "一采")), countFont.advanceWidth(t("Second pass", "二采"))) + 6 + 112 <= (tune.width - 12) / 2 ? 2 : 1
                            FontMetrics { id: countFont; font.family: backend.fontFamily; font.pixelSize: 13 }
                            Repeater {
                                model: tune.rows.length
                                RowLayout {
                                    id: line
                                    required property int index
                                    readonly property var modelData: tune.rows[index] || ({name: "", type: ""})
                                    readonly property var words: ({steps: t("First pass", "一采"), refine_steps: t("Second pass", "二采"), strength: t("Strength", "强度")})
                                    // No steps in the second pass is one pass.
                                    readonly property bool second: modelData.name === "refine_steps"
                                    readonly property bool twice: second && page.twice(page.chosen)
                                    readonly property bool none: second && page.onePass(page.chosen)      // no count of its own changes that
                                    Layout.fillWidth: true; Layout.preferredHeight: Math.max(page.small ? 32 : 36, countName.implicitHeight + 6); Layout.preferredWidth: 1; spacing: page.small ? 4 : counts.columns > 1 ? 6 : 12
                                    // A second pass has as many steps as its piece allows: below the fewest it is off, and from there it comes back with those.
                                    function pass2(value) { return value >= modelData.min ? value : twice ? 0 : modelData.min }
                                    function tell(value) { if (second) accel.adjust(page.chosen.slots[0], page.chosen.id, value > 0 ? {two_pass: true, refine_steps: value} : {two_pass: false}); else accel.tune(page.chosen.slots[0], page.chosen.id, modelData.name, value) }
                                    FText { id: countName; text: line.words[line.modelData.name] || line.modelData.name; color: page.quietInk; Layout.fillWidth: true; wrapMode: counts.columns > 1 ? Text.NoWrap : Text.Wrap; font.pixelSize: page.small ? 12 : counts.columns > 1 ? 13 : 15 }
                                    Stepper { objectName: "accelSteps"; compact: page.small; visible: line.modelData.type === "int"; what: line.words[line.modelData.name] || ""; value: !visible || line.second && !line.twice ? 0 : line.modelData.value; low: !visible || line.second ? 0 : line.modelData.min; high: visible && !line.none ? line.modelData.max : 0; onWanted: function(value) { line.tell(line.second && value > 0 ? line.pass2(value) : value) } }
                                    Choices { visible: line.modelData.type === "choice"; rows: visible ? line.modelData.choices.map(function(value) { return {id: value, text: value + "×"} }) : []; value: line.modelData.value; onWanted: function(value) { line.tell(value) } }
                                }
                            }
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
                        AccelGlyph { anchors.verticalCenter: parent.verticalCenter; path: "M12 5v14M5 12h14"; size: 16; ink: page.quietInk }
                        FText { anchors.verticalCenter: parent.verticalCenter; text: t("Paste link", "粘贴链接"); wrapMode: Text.NoWrap; font.pixelSize: 13; color: openLink.hovered ? page.tone.bright : page.quietInk } } }
                    Accessible.name: address.Accessible.name
                    onClicked: { linkBox.opened = true; address.forceActiveFocus() }
                }
                // A piece of one's own, at the foot of every kind: a link, what it holds, and one key to add it.
                Rectangle {
                    id: linkBox
                    objectName: "accelLinkBox"
                    Layout.fillWidth: true; implicitHeight: 52; radius: 14; color: page.cardInk; visible: page.view.links === true && (!page.small || opened || !!page.link || address.text !== "")
                    property bool opened: false          // in a small window it is a key until it is asked for: the list above gets the room
                    border.width: address.activeFocus ? 2 : 0; border.color: theme.accent
                    AccelGlyph { id: chain; x: 14; anchors.verticalCenter: parent.verticalCenter; size: 18; ink: address.activeFocus ? theme.accent : page.faintInk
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
                                            Rectangle { id: dot; visible: offer.able.length > 1; y: 4; width: 18; height: 18; radius: 9; color: "transparent"; opacity: file.row.can ? 1 : .4
                                                border.width: file.on ? 5 : 1.5; border.color: file.on ? theme.accent : page.faintInk }
                                            Column {
                                                id: fileWords
                                                x: dot.visible ? 28 : 0; y: 2; width: parent.width - x; spacing: 2
                                                FText { id: fileName; width: parent.width; font.pixelSize: 15; font.weight: Font.Bold; wrapMode: Text.NoWrap; elide: Text.ElideMiddle; color: file.row.can ? theme.text : page.quietInk
                                                    text: file.row.name + (file.row.kind === "lora" && file.row.told ? " " + t("{a} steps", "{a} 步", {a: file.row.steps}) : "") }
                                                FText { visible: file.row.can; width: parent.width; font.pixelSize: 13; color: page.quietInk
                                                    text: [page.small ? "" : page.kindWords.sampler, win.gb(file.row.bytes), file.row.had === "used" && !page.toCome ? t("In use", "正在使用") : file.row.had === "on" || file.row.had === "used" ? t("Chosen", "已选") : file.row.had ? t("On the list already", "已在列表中") : t("Can be used", "可以使用")].filter(Boolean).join(" · ") }
                                                FText { objectName: "accelFileUnsure_" + file.index; visible: file.row.can && file.row.sure === false; width: parent.width; font.pixelSize: 13; color: page.quietInk
                                                    text: t("No settings from the author were found. Common settings are used, and results may be poor.", "未找到作者的设置，按常用设置生成，效果可能不理想") }
                                                Row { visible: !file.row.can; width: parent.width; spacing: 6
                                                    AccelGlyph { y: 2; path: "M12 4 21 20H3zM12 10v4M12 17.2v.1"; ink: theme.warning; size: 16 }
                                                    FText { objectName: "accelFileWhy_" + file.index; width: parent.width - 22; font.pixelSize: 13; color: page.quietInk; text: page.linkWhy(file.row.why) } }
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
    function reveal(card) {
        if (!card || !card.lit) return
        shownCard = card
        toSight()
        settled.restart()           // the list may be made anew with it: where the card stands is known a moment later
    }
    function toSight() {
        if (!shownCard || !shownCard.lit) return
        var y = shownCard.mapToItem(inside, 0, 0).y, most = Math.max(0, scroll.contentHeight - scroll.height), edge = small ? 6 : 24
        if (y + shownCard.height + edge > scroll.contentY + scroll.height) scroll.contentY = Math.min(most, y + shownCard.height + edge - scroll.height)
        else if (y - 8 < scroll.contentY) scroll.contentY = Math.max(0, y - 8)
    }
    Timer { id: settled; interval: 80; onTriggered: page.toSight() }
    // What was found is shown where it will stand, and in sight.
    readonly property string linkState: link ? link.state : ""
    onLinkStateChanged: {
        if (linkState === "found" && link.chosen && kindOf("sampler")) tab = kindOf("sampler").id
        if (linkState === "found" || linkState === "failed") address.selectAll()        // the next one written or pasted takes its place
        if (linkState) toFound.restart()
    }
    Timer { id: toFound; interval: 30; onTriggered: lower.contentY = Math.max(0, lower.contentHeight - lower.height) }

    // ---- the foot: how long, what for, and the one key ---------------------------------------------------------
    readonly property string line: {
        if (!installed) return t("Available after FreeVideo is installed", "安装 FreeVideo 后可以更换")
        if (!ready) return ""
        if (apply.state === "changing") return ""
        if (apply.state === "away") return unstopped(apply.missing ? t("The folder \"{name}\" is missing", "文件夹“{name}”不在了", {name: apply.away}) : win.diskProblem("disconnected", diskName(apply.away)))
        if (apply.short > 0) return t("The disk is {size} short", "磁盘空间还差 {size}", {size: win.gb(apply.short < 1e9 ? apply.short : Math.ceil(apply.short / 1e8) * 1e8)})
        if (loading && loading.reason === "disk_space") return t("Not enough disk space", "磁盘空间不足")
        if (loading && loading.reason === "offline") return t("No network. The download continues when it is back", "没有网络，恢复后自动继续下载")
        if (apply.state === "failed") return t("The download stopped. The {size} already downloaded is kept", "下载中断，已下载的 {size} 会保留", {size: win.gb(loading ? loading.done : 0)})
        if (apply.state === "paused") return t("The {size} already downloaded is kept", "已下载的 {size} 会保留", {size: win.gb(loading ? loading.done : 0)})
        if (loading && loading.state === "downloading") {
            var left = loading.speed > 0 ? Math.max(1, Math.ceil((loading.bytes - loading.done) / loading.speed / 60)) : 0
            var used = page.sets.filter(function(row) { return row.id === view.in_use })[0]
            var words = apply.instead ? insteadWords : used ? t("\"{name}\" is used until the download ends, then it changes by itself", "下载期间使用“{name}”，完成后自动更换", {name: nameOfSet(used)})
                             : t("The present set is used until the download ends, then it changes by itself", "下载期间使用现在这一套，完成后自动更换")
            return left ? words + " · " + t("about {n} min left", "剩余约 {n} 分钟", {n: left}) : words
        }
        if (apply.instead) return insteadWords
        if (apply.state === "lost") return ""
        if (making && (apply.state !== "same" || waiting)) return unstopped(t("The video being made and those queued are not affected.", "正在生成和已排队的视频不受影响。"))
        if (reading) return slow ? checkWords : ""
        if (unread) return unreadWords
        if (view.parts === "light") return unstopped(t("Each part of a video made in parts uses the Light level.", "分段生成时，每段使用轻量档。"))
        if (view.parts === "medium") return unstopped(t("Each part of a video made in parts uses the Medium level.", "分段生成时，每段使用标准档。"))
        if (apply.state === "ready" && ["weights", "engine", "process"].indexOf(apply.waits) >= 0) return t("The first video after the change takes longer", "更换后，第一条视频用时较长")
        return ""
    }
    function unstopped(words) { return words.replace(/[.。]$/, "") }           // one short line beside a key ends without a full stop, like the others there
    readonly property string insteadWords: t("Using the recommended set for now", "暂时用推荐的加速生成视频")     // a file of the set in use is gone
    readonly property string unreadWords: t("No time estimate yet", "暂时无法给出预计时间")
    readonly property string firstWords: t("The time shows after the first video", "用时在第一次生成后显示")      // a time is only that of this set's own videos here
    readonly property string checkWords: t("Checking this computer…", "正在检查这台电脑…")
    // Pressed while a video was being made: the next one uses the set, and until then one may think again.
    property bool waiting: false
    readonly property bool toCome: waiting && apply.state === "same"        // on the page already, not yet in use
    onMakingChanged: if (!making) waiting = false
    readonly property bool troubled: ready && !!loading && (loading.state === "failed" || loading.reason === "disk_space" || loading.reason === "offline") || apply.short > 0 || apply.state === "away"
    function diskName(name) { return /^[A-Z]:$/.test(name) ? t("Drive {letter}", "{letter} 盘", {letter: name[0]}) : name }      // a drive of Windows without a name of its own
    readonly property string fetchWords: !fetched(apply.bytes) ? t("Use this set", "使用这一套") : apply.same ? t("Download again · {size}", "重新下载 · {size}", {size: win.gb(apply.bytes)}) : t("Download and use · {size}", "下载并使用 · {size}", {size: win.gb(apply.bytes)})
    readonly property string keyWords: !installed ? t("Install", "安装") : !ready ? "" : ({same: waiting ? t("Changes after this video", "当前视频完成后更换") : t("In use", "正在使用"), ready: t("Use this set", "使用这一套"), lost: t("Add again", "重新添加"),
        download: fetchWords, paused: t("Continue download", "继续下载"), failed: t("Continue download", "继续下载"),
        downloading: loading && loading.reason === "offline" ? t("{n}% downloaded", "已下载 {n}%", {n: percent}) : t("Downloading {n}%", "下载中 {n}%", {n: percent}), cannot: t("Not available", "无法使用"), away: t("Not available", "无法使用"), changing: t("Changing…", "正在更换…")})[apply.state] || ""
    function pickFile(again) { address.text = ""; accel.pickFile(t("Choose a LoRA file", "选择 LoRA 文件"), t("LoRA files", "LoRA 文件"), again) }
    // The topmost piece whose file is gone, and then the next one: its kind is opened, and its file is asked for.
    function addAgain() { for (var i = layers.length - 1; i >= 0; i--) if (layers[i].lost) { pick(layers[i].key); break } pickFile(true) }
    Item {
        id: foot
        anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
        anchors.leftMargin: page.small ? 20 : 36; anchors.rightMargin: 20; anchors.bottomMargin: 28
        // Its height does not follow what is said in it: nothing around it moves when the time comes. A second line of words grows upwards.
        height: 80 + Math.max(0, right.implicitHeight - 92)
        Item {
            id: eta
            anchors.left: parent.left; anchors.bottom: parent.bottom; visible: page.ready; height: 74; implicitWidth: Math.max(about.width, figure.implicitWidth); width: implicitWidth
            readonly property int asked: page.view.ask ? page.view.ask.seconds : 0       // the view is empty for a moment as the page is left
            readonly property bool awaited: seconds == null && page.reading && page.view.state !== "cannot_run"
            readonly property bool none: seconds == null && !awaited
            readonly property var seconds: page.ready && page.view.estimate ? page.view.estimate.seconds : null
            FText { id: about; objectName: "accelTimeOf"; anchors.bottom: parent.bottom; anchors.bottomMargin: !eta.none ? 54 : lineCount > 1 ? 2 : 13; width: Math.min(implicitWidth, foot.width - keys.implicitWidth - 16); font.pixelSize: 13; color: page.quietInk
                text: !eta.none ? t("A {length} video on this computer", "这台电脑做 {length}视频，预计", {length: page.lasting(eta.asked)})
                    : page.view.state === "cannot_run" || page.unread ? "" : page.view.first_use ? page.firstWords : page.unreadWords }
            Row { id: figure; visible: !eta.none; spacing: 6; anchors.bottom: parent.bottom; height: 50
            FText { objectName: "accelTimeAbout"; visible: eta.seconds != null && page.view.sure !== true; text: t("about", "约"); wrapMode: Text.NoWrap; font.pixelSize: 20; anchors.baseline: time.baseline }      // worked out from this set's videos of another size or length
            FText { id: time; objectName: "accelTime"; wrapMode: Text.NoWrap; font.pixelSize: page.small ? 30 : 40; font.weight: Font.Bold; height: 50; lineHeight: 1; verticalAlignment: Text.AlignVCenter
                property real shown: eta.seconds == null ? 0 : eta.seconds
                Behavior on shown { enabled: !page.calm; NumberAnimation { duration: 360; easing.type: Easing.OutCubic } }
                text: eta.awaited ? " " : page.span(shown)
                Rectangle { objectName: "accelTimeWaits"; visible: eta.awaited; width: page.small ? 116 : 150; height: page.small ? 24 : 32; radius: 8; anchors.verticalCenter: parent.verticalCenter; color: page.tone.waits } } }
        }
        Column {
            id: right
            anchors.right: parent.right; anchors.bottom: parent.bottom; spacing: 8; width: Math.max(keys.implicitWidth, parent.width - (eta.visible ? eta.implicitWidth : 0) - 24)
            Row {
                anchors.right: parent.right; spacing: 6; visible: page.line !== ""; width: Math.min(implicitWidth, parent.width)
                FText { id: said; objectName: "accelLine"; text: page.line; font.pixelSize: 13; color: page.quietInk; horizontalAlignment: Text.AlignRight
                    property real first: 0          // how long the first line is: the mark goes with it, also when the words need two
                    onLineLaidOut: function(line) { if (line.number === 0) first = line.implicitWidth }
                    width: Math.min(implicitWidth, right.width - (page.troubled ? 22 : 0) - (again.visible ? again.implicitWidth + 6 : 0) - (elsewhere.visible ? elsewhere.implicitWidth + 10 : 0)); Accessible.role: Accessible.AlertMessage; Accessible.name: text
                    AccelGlyph { objectName: "accelMark"; visible: page.troubled; path: "M12 4 21 20H3zM12 10v4M12 17.2v.1"; ink: theme.warning; size: 16
                        x: parent.width - Math.min(parent.first, parent.width) - 22; y: Math.round((parent.height / Math.max(1, parent.lineCount) - height) / 2) + 2 }
                    SequentialAnimation { id: blink; loops: page.calm ? 1 : 2; NumberAnimation { target: said; property: "opacity"; to: .25; duration: 110 } NumberAnimation { target: said; property: "opacity"; to: 1; duration: 190 } }
                }
                Button {
                    id: again
                    objectName: "accelCheckAgain"; visible: page.unread && page.line === page.unreadWords; padding: 0; implicitHeight: againWord.implicitHeight; hoverEnabled: true
                    background: Rectangle { color: "transparent"; radius: 4; border.width: again.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: FText { id: againWord; text: t("Retry", "重试"); wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: again.hovered ? theme.accentHover : theme.accent }
                    onClicked: accel.check()
                }
                Button {
                    id: elsewhere
                    objectName: "accelElsewhere"; anchors.baseline: said.baseline; visible: page.apply.elsewhere === true; leftPadding: 4; rightPadding: 0; topPadding: 0; bottomPadding: 0; implicitHeight: elsewhereWord.implicitHeight; hoverEnabled: true
                    background: Rectangle { color: "transparent"; radius: 4; border.width: elsewhere.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    contentItem: FText { id: elsewhereWord; text: t("Save elsewhere", "换个位置"); wrapMode: Text.NoWrap; font.pixelSize: 13; font.weight: Font.DemiBold; color: elsewhere.hovered ? theme.accentHover : theme.accent }
                    onClicked: saving.open()
                }
            }
            RowLayout {      // as wide as the wardrobe above, wherever the keys leave room
                id: keys
                anchors.right: parent.right; spacing: 8; width: Math.max(wardrobe.width, implicitWidth)
                Pill { id: size; objectName: "accelSize"; visible: page.ready; Layout.fillWidth: !go.visible
                    text: page.ready ? [page.lasting(page.view.ask.seconds), page.view.ask.ratio, page.sizeName(page.view.ask.pixels)].join(" · ") : ""
                    onClicked: asking.opened ? asking.close() : asking.open() }
                RoundKey { filled: true; visible: page.apply.state === "downloading" && !!page.loading && page.loading.ours === true; objectName: "accelPause"; width: 44; height: 44; path: "M9 6v12M15 6v12"; tip: t("Pause", "暂停"); onClicked: accel.pause() }
                // Paused, stopped, or another set is looked at meanwhile: the download is given up, and what is in use stays.
                Pill { visible: !!page.loading && ["paused", "failed", "same", "lost"].indexOf(page.apply.state) >= 0; objectName: "accelStop"; text: t("Cancel download", "取消下载"); onClicked: accel.stop() }
                Pill { visible: page.waiting && page.apply.state === "same" && !page.loading; objectName: "accelTakeBack"; text: t("Cancel", "取消"); onClicked: { page.waiting = false; page.asked = false; accel.takeBack() } }
                Pill {
                    id: go
                    objectName: "accelGo"
                    // What is in use says so in its row: no key is there for what is done already.
                    strong: true; text: page.keyWords; visible: text !== "" && !(page.installed && page.apply.state === "same" && !page.waiting); Layout.fillWidth: true; Layout.minimumWidth: Math.max(140, implicitWidth)
                    readonly property bool quiet: page.installed && ["same", "downloading", "cannot", "away", "changing"].indexOf(page.apply.state) >= 0
                    readonly property bool waits: page.installed && page.reading && !page.known && !quiet
                    readonly property bool adding: page.apply.state === "lost" && page.placing       // the file is on its way
                    enabled: !quiet && !waits && !adding
                    opacity: waits || adding ? .45 : 1
                    HoverHandler { id: over }
                    FToolTip { visible: go.waits && over.hovered && !win.dialogShown; text: page.checkWords }
                    onClicked: { if (!page.installed) page.installAsked(); else if (page.apply.state === "lost") page.addAgain(); else { page.asked = !page.making; page.waiting = page.making && page.apply.state === "ready"; accel.use() } }
                    background: Rectangle {
                        radius: 22; color: page.installed && ["same", "cannot", "away"].indexOf(page.apply.state) >= 0 ? "transparent" : page.apply.state === "downloading" ? page.tone.load : page.apply.state === "changing" ? page.tone.loaded : go.hovered ? page.tone.goOver : theme.accent
                        border.width: go.visualFocus ? 2 : page.waiting && page.apply.state === "same" ? 1.5 : 0; border.color: theme.accentHover
                        Rectangle {      // the key is the bar
                            visible: page.apply.state === "downloading"; radius: 22; height: parent.height; width: Math.max(44, parent.width * page.percent / 100); color: page.tone.loaded
                        }
                    }
                    contentItem: FText { text: go.text; wrapMode: Text.NoWrap; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; font.pixelSize: 15; font.weight: Font.Bold
                        color: !page.installed ? page.tone.goInk : page.apply.state === "same" ? page.waiting ? page.tone.bright : page.tone.used : page.apply.state === "cannot" || page.apply.state === "away" ? page.quietInk : page.apply.state === "downloading" || page.apply.state === "changing" ? page.tone.bright : page.tone.goInk }
                }
            }
        }
    }
    function sizeName(pixels) { return pixels > .9 && pixels < 1.1 ? "1M" : pixels + "M" }

    // What the time is worked out for.
    Popup {
        id: asking
        // It belongs to its key: a press anywhere else closes it, and so does the key. It stands clear of the line above the keys.
        objectName: "accelAsking"
        parent: size; width: 320; padding: 18; x: keys.width - size.x - width; y: keys.height - right.height - 10 - height; focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        background: Sheet { MouseArea { anchors.fill: parent; onPressed: forceActiveFocus() } }      // a press beside the field is done with it too
        onAboutToHide: length.finish(true)
        readonly property var ask: page.ready ? page.view.ask : ({seconds: 5, ratio: "16:9", pixels: .98})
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
                    onWanted: function(value) { accel.setAsk(value, asking.ask.ratio, asking.ask.pixels) }
                    onBrought: function(end) { lasts.end = end; soon.restart() }
                    onTypingChanged: if (typing) lasts.end = ""
                }
            }
            FText { text: t("Aspect ratio", "比例"); color: page.quietInk }
            GridLayout {
                columns: 4; columnSpacing: 6; rowSpacing: 6; uniformCellWidths: true; Layout.fillWidth: true
                Repeater {
                    model: ["16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3", "21:9"]
                    Button {
                        id: ratio
                        required property string modelData
                        objectName: "accelRatio_" + modelData
                        readonly property bool on: modelData === asking.ask.ratio
                        readonly property var sides: modelData.split(":").map(Number)
                        Layout.fillWidth: true; implicitHeight: 58; padding: 0; hoverEnabled: true
                        background: Rectangle { radius: 10; color: ratio.on ? theme.accent : ratio.hovered ? page.tone.choiceOver : page.tone.choice; border.width: ratio.visualFocus ? 2 : 0; border.color: page.tone.bright }
                        contentItem: Item { Column { anchors.centerIn: parent; spacing: 5
                            Item { width: 22; height: 20; anchors.horizontalCenter: parent.horizontalCenter
                                Rectangle { anchors.centerIn: parent; width: ratio.sides[0] * 20 / Math.max(ratio.sides[0], ratio.sides[1]); height: ratio.sides[1] * 20 / Math.max(ratio.sides[0], ratio.sides[1]); radius: 3; color: "transparent"; border.width: 1.6; border.color: ratio.on ? page.tone.goInk : page.tone.plain } }
                            FText { text: ratio.modelData; font.pixelSize: 12; font.weight: ratio.on ? Font.Bold : Font.Normal; color: ratio.on ? page.tone.goInk : page.tone.plain; anchors.horizontalCenter: parent.horizontalCenter } } }
                        Accessible.role: Accessible.RadioButton; Accessible.name: modelData; Accessible.checked: on
                        onClicked: { length.finish(true); accel.setAsk(length.now, modelData, asking.ask.pixels) }
                    }
                }
            }
            FText { text: t("Size", "清晰度"); color: page.quietInk }
            RowLayout {
                spacing: 6; Layout.fillWidth: true
                Repeater {
                    model: [.5, .75, .98, 1.5, 2]
                    Button {
                        id: pixels
                        required property real modelData
                        readonly property bool on: Math.abs(modelData - asking.ask.pixels) < .01
                        Layout.fillWidth: true; Layout.preferredWidth: 1; implicitHeight: 36; padding: 0; hoverEnabled: true
                        background: Rectangle { radius: 10; color: pixels.on ? theme.accent : pixels.hovered ? page.tone.choiceOver : page.tone.choice; border.width: pixels.visualFocus ? 2 : 0; border.color: page.tone.bright }
                        contentItem: FText { text: page.sizeName(pixels.modelData); font.pixelSize: 13; font.weight: pixels.on ? Font.Bold : Font.Normal; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; color: pixels.on ? page.tone.goInk : page.tone.plain }
                        Accessible.role: Accessible.RadioButton; Accessible.name: page.sizeName(modelData); Accessible.checked: on
                        onClicked: { length.finish(true); accel.setAsk(length.now, asking.ask.ratio, modelData) }
                    }
                }
            }
        }
    }

    Popup {
        id: pasting
        objectName: "accelPasting"
        property string wrong: ""       // why the code was not taken: it stays until the code is changed, and the field stays where it is
        parent: Overlay.overlay; x: Math.round((parent.width - width) / 2); y: Math.round((parent.height - height + (wrong ? wrongWords.height + 8 : 0)) / 2)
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
            FText { text: t("Paste a share code", "粘贴分享码"); font.pixelSize: theme.section; font.weight: Font.DemiBold }
            FField { id: code; objectName: "accelCode"; Layout.fillWidth: true; implicitHeight: 46; placeholderText: "FV-"; onTextChanged: { pasting.wrong = ""; pasting.hurried = false; if (pasting.opened) reads.restart() } onAccepted: pasting.put()
                Keys.onDownPressed: { for (var i = 0; i < pieces.count; i++) if (pieces.itemAt(i).enabled) { pieces.itemAt(i).forceActiveFocus(Qt.TabFocusReason); return } } }
            FText { id: wrongWords; objectName: "accelCodeWrong"; visible: text !== ""; text: pasting.wrong; Layout.fillWidth: true; Layout.topMargin: -8; font.pixelSize: 13; color: theme.danger; Accessible.role: Accessible.AlertMessage; Accessible.name: text }
            FText { objectName: "accelCodeSame"; visible: pasting.alike; text: t("The same as the present set", "和现在这一套一样"); font.pixelSize: 15; font.weight: Font.DemiBold }
            FText { objectName: "accelCodeNewer"; visible: !!pasting.found && pasting.found.newer > 0; Layout.fillWidth: true; Layout.topMargin: -6; font.pixelSize: 13; color: page.quietInk
                text: pasting.found ? page.newerWords(pasting.found.newer) : "" }
            GridLayout {
                id: sums
                visible: pasting.rows.length + pasting.missing.length > 0; columns: 2; rowSpacing: 4; columnSpacing: 12
                readonly property var made: pasting.found ? pasting.found.made : ({seconds: null, delta: null, bytes: 0, first_use: false, sure: false})
                readonly property bool timed: made.seconds != null
                readonly property real gap: made.delta == null ? 0 : made.delta
                FText { objectName: "accelCodeName"; Layout.fillWidth: true; text: pasting.found && pasting.found.name ? pasting.found.name : t("Shared set", "分享来的一套"); wrapMode: Text.NoWrap; elide: Text.ElideRight; font.pixelSize: 15; font.weight: Font.DemiBold }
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
                                readonly property string gains: !row.can ? page.whyNot(row) : row.against ? t("Not together with {piece}", "不能和 {piece} 一起用", {piece: row.against}) : [row.instead || Math.abs(row.delta || 0) >= 1 ? page.apart(row) : "", row.host && row.bytes > 0 ? page.siteOf(row.host) : "", row.bytes > 0 ? win.gb(row.bytes) : ""].filter(Boolean).join(" · ") || (row.gone ? "" : page.lineOf(row.line))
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
                                    text: absent.row.waits ? t("Reading the link…", "正在读取…") : absent.row.why ? page.linkWhy(absent.row.why) : t("Not included; yours is kept", "未包含，沿用现在的") }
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
        parent: Overlay.overlay; x: Math.round((parent.width - width) / 2); y: Math.round((parent.height - height) / 2)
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
                FText { text: t("Where to save", "保存位置"); font.pixelSize: theme.section; font.weight: Font.DemiBold; Layout.fillWidth: true }
                FText { objectName: "accelPlacesSay"; Layout.fillWidth: true; color: page.quietInk; text: t("New downloads are saved here. The models already on this computer stay where they are and keep working.", "新下载的模型保存在这里。已有的模型不移动，照常使用。") }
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
        property bool undo: false
        property bool restore: false
        function say(text, undo, restore) { if (!text) return; toast.words = text; toast.undo = !!undo; toast.restore = !!restore; opacity = 1; clock.interval = undo || restore ? 5000 : 2600; clock.restart() }
        parent: pasting.opened ? Overlay.overlay : page
        // It keeps to the pyramid's side: it never covers the kinds.
        readonly property real room: !pasting.opened && page.ready ? wardrobe.x : page.width
        x: Math.round((parent ? pasting.opened ? parent.width : room : 0) / 2 - width / 2); y: 72; z: 40; opacity: 0; visible: opacity > 0
        width: Math.min(saying.implicitWidth + 36, room - 24); height: saying.implicitHeight + 18; radius: 20; color: page.tone.toast
        Behavior on opacity { NumberAnimation { duration: 200 } }
        Timer { id: clock; onTriggered: toast.opacity = 0 }
        Accessible.role: Accessible.AlertMessage; Accessible.name: toast.words
        Row {
            id: saying
            anchors.centerIn: parent; spacing: 14
            FText { objectName: "accelToast"; text: toast.words; width: Math.min(implicitWidth, toast.room - 60 - (back.visible ? back.implicitWidth + 14 : 0)); anchors.verticalCenter: parent.verticalCenter }
            FText { id: back; anchors.verticalCenter: parent.verticalCenter; wrapMode: Text.NoWrap; visible: toast.undo || toast.restore; text: t("Undo", "撤销"); color: theme.accent; font.weight: Font.DemiBold
                MouseArea { anchors.fill: parent; anchors.margins: -8; cursorShape: Qt.PointingHandCursor; onClicked: { toast.opacity = 0; toast.restore ? accel.restore() : accel.undo() } } }
        }
    }

    Shortcut { sequences: [StandardKey.Undo]; enabled: page.visible && !page.renaming && !pasting.opened && !saving.opened; onActivated: accel.undo() }
    Shortcut { sequences: [StandardKey.Redo]; enabled: page.visible && !page.renaming && !pasting.opened && !saving.opened; onActivated: accel.redo() }
    Shortcut { sequences: [StandardKey.Paste]; enabled: page.visible && !page.renaming && !pasting.opened && !saving.opened; onActivated: page.pasted() }
    TextEdit { id: clip; visible: false }       // what is on the clipboard: a code goes to its sheet, an address to the field for one
    function pasted() {
        clip.clear(); clip.paste()
        var text = clip.text.trim(); clip.clear()
        if (view.links === true && !/^fv-/i.test(text) && /^[^\s\/]+\/\S+$/.test(text)) { if (placing) return; address.text = text; address.forceActiveFocus(); toFound.restart(); accel.closeLink() }
        else { pasting.open(); code.paste() }
    }
}
