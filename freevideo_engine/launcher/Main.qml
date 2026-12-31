import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

ApplicationWindow {
    id: win
    title: unifiedChrome ? "" : "FreeVideo"
    readonly property bool unifiedChrome: Qt.platform.os === "osx"
    color: unifiedChrome ? theme.canvas : theme.bg
    width: 1280; height: 860
    property var s: initialState
    // Controls take the window's font; plain text items bind the same list (FText and the few below).
    font.family: backend.fontFamily
    // The web page's settings change the same interface language; take it when the launcher comes back to the front.
    onActiveChanged: if (active) { backend.followSavedLanguage(); if (driverCard) backend.recheckDriver() }
    readonly property var downloads: backend.downloadList
    // Keep expansion by family across language changes and new checked lists.
    property var downloadExpanded: ({})
    Connections { target: backend; function onChanged() { win.s = backend.state } }
    property bool settingsOpen: false
    // The models page: the open model's key ("" is the list) and the one action waiting for a second click ("cancel:key").
    property string modelOpen: ""
    property string modelConfirm: ""
    readonly property var modelRows: s.model_list || []
    readonly property string installedKeys: modelRows.filter(function(m) { return m.state === "installed" }).map(function(m) { return m.key }).join(",")
    readonly property string otherKeys: modelRows.filter(function(m) { return m.state !== "installed" }).map(function(m) { return m.key }).join(",")
    function modelRow(key) { for (var i = 0; i < modelRows.length; i++) if (modelRows[i].key === key) return modelRows[i]; return null }
    function kindWord(m) { return m.group === "video" ? t("Video", "视频") : m.group === "image" ? t("Image", "图像") : t("Text", "文本") }
    // The list says what a model costs: an installed one what it takes on disk, one not confirmed what is still to download.
    function modelSize(m) {
        if (!m || m.bytes <= 0) return ""
        if (m.state === "installed") return t("{size} on disk", "占用 {size}", {size: gb(m.bytes)})
        if (m.state === "downloading") return gb(m.bytes)
        return ""   // not installed: no size in the list (models page r13); the plan before downloading says it
    }
    function modelDisk(m) {
        if (!m || m.bytes <= 0) return ""
        if (m.state === "installed" || m.state === "downloading") return gb(m.bytes)
        return m.shared > 0 ? t("About {total}, {shared} of it shared with installed models", "约 {total}，其中 {shared} 与已安装的模型共用", {total: gb(m.bytes), shared: gb(m.shared)})
                           : t("About {total}", "约 {total}", {total: gb(m.bytes)})
    }
    function modelPct(m) { return m && m.bytes > 0 ? Math.min(100, Math.floor(100 * m.done / m.bytes)) : 0 }
    function modelEta(m) {
        var r = m && m.rate || 0
        if (!(r > 0) || !m || !(m.left > 0)) return t("Downloading", "下载中")
        var minutes = Math.max(1, Math.ceil(m.left / r / 60))
        return minutes >= 60 ? t("About {n} h left", "剩余约 {n} 小时", {n: Math.ceil(minutes / 60)}) : t("{n} min left", "剩余 {n} 分钟", {n: minutes})
    }
    // Where a full disk is made room on: the list of what the models take. It needs nothing running, only an installation.
    readonly property bool filesShown: !!s.selected && shelf.view.failed !== true
    function showFiles() { modelOpen = ""; modelsPane.method = "auto"; pane = "models"; modelsPane.toFiles() }
    // Which page is right of the side bar: the launch/install page, or a page of its own.
    property string pane: "page"
    onPaneChanged: { settingsOpen = pane === "settings"; terminalOpen = pane === "terminal"; if (pane !== "models") { modelOpen = ""; modelConfirm = "" } }
    onSettingsOpenChanged: if (settingsOpen) pane = "settings"; else if (pane === "settings") pane = "page"
    onTerminalOpenChanged: if (terminalOpen) pane = "terminal"; else if (pane === "terminal") pane = "page"
    // Full pages: the same column as the launch page.
    readonly property real paneColumn: Math.min(content.width - (narrow ? 24 : compact ? 36 : 64), 820)
    // Any dialog open: a hover tip of the page behind it is closed (the pointer stays on its control under the shade).
    readonly property bool dialogShown: adalnDialog.visible || modelDialog.visible || archivesDialog.visible || updateDialog.visible
        || releaseNotesPopup.visible || diskDialogOpen || licensesOpen || cleanupConfirm || releaseConfirm || closePending || closeChoice !== "" || !!stopAsk || !!s.notice
    property bool terminalOpen: false
    property bool lanPasswordEditing: false
    function firstLanLink() { return s.access_links && s.access_links.length ? s.access_links[0] : "" }
    property bool lanPasswordShown: false
    property bool lanProgramsReplacing: false
    function goToLanAccess() { settingsTab = "general"; showLanAccess.restart() }
    // Once the tab is laid out: the switch in view, its focus ring shown.
    Timer {
        id: showLanAccess; interval: 60
        onTriggered: {
            const flick = settingsScroll.contentItem, y = lanAccess.mapToItem(flick.contentItem, 0, 0).y
            flick.contentY = Math.max(0, Math.min(y - (flick.height - lanAccess.height) / 2, flick.contentHeight - flick.height))
            lanAccess.forceActiveFocus(Qt.TabFocusReason)
        }
    }
    property bool confirmArchives: false  // the in-place "delete the imported ZIPs?" step
    property bool archivesExpanded: false
    property string settingsTab: "downloads"
    property string modelInfo: "video"
    property bool modelInfoOpen: false
    property bool closePending: false
    // What closing asks about the ComfyUI this launcher started: "running", "generating", or "unknown" (its queue
    // could not be read); "" is no question.
    property string closeChoice: ""
    property int closeWaiting: 0
    property bool closeDownloading: false
    // On a download's progress row: with no FreeVideo running the window closes without a question, so this says it there.
    readonly property string downloadGoesOn: t("The download continues in the background after this window is closed.", "关闭窗口后，会在后台继续下载。")
    property string closePlace: "tray"
    property var stopAsk: null
    property bool cleanupConfirm: false
    property bool releaseConfirm: false
    property bool accepted: false
    property bool manualUpdate: false
    readonly property bool updateDialogWanted: !s.busy && (s.update.remind || manualUpdate)
    property bool releaseNotesOpen: false
    property bool licensesOpen: false
    property var licensesOf: null       // the makers of accelerations, where the window was asked for those; else what a consent accepts
    property string licensesAt: ""      // the one it opens at
    property string previousStatus: ""
    property bool previousJobWait: false
    property string previousReview: ""
    property bool compact: width < 1000
    property bool narrow: width < 640
    property bool shortWindow: height < 700
    property bool firstPickOffline: false
    onFirstPickOfflineChanged: backend.pickOffline(firstPickOffline)
    // Model packages alone: the environment comes from the internet, and there certainly is none (session.needs_connection).
    readonly property bool noInternet: !!s.offline.no_internet && (s.page === "comfy" ? firstPickOffline : offlineSelected)
    readonly property string noInternetText: t("Connect to the internet to install the environment.", "运行环境需要联网安装。请连接网络后继续。")
    // The folders the person chose; those of imported packages are used as well, and named by what the packages hold.
    readonly property bool reuseSelected: (s.own_model_folders || []).length > 0
    // The model step of a first automatic install: download the models, or use existing model folders. Every other way
    // into the model step (an installation already there, the offline environment, model packages) keeps its page.
    readonly property bool firstModels: !!s.first_models
    // A click checks the card at once (and unchecks the other): the two cards follow the folders actually chosen again.
    function rebindModelSource() {
        downloadModelsChoice.checked = Qt.binding(() => !reuseSelected)
        useFoldersChoice.checked = Qt.binding(() => reuseSelected)
    }
    onModelInfoOpenChanged: if (modelInfoOpen) backend.prepareDownloadList(); else backend.setDownloadScope("video")
    readonly property bool manualEnvironment: s.offline.runtime_supported !== false && s.form.new_comfy && s.form.environment_method === "manual"
    readonly property bool usingRuntime: manualEnvironment && s.offline.runtime
    function chooseOffline() { backend.edit("new_comfy", true); backend.edit("environment_method", "manual") }
    // "Offline install" on the first page: the Environment ZIP import page; with no runtime package (Mac, Linux), the model step's offline packages.
    function offlineFromFirstPage() {
        firstPickOffline = false
        if (s.offline.runtime_supported === false) { backend.edit("model_method", "manual"); backend.action("primary", false) }
        else chooseOffline()
    }
    readonly property bool needsRuntime: s.page === "comfy" && manualEnvironment && !s.offline.runtime
    // An imported environment can take its models from packages or download them.
    readonly property bool offlineSelected: s.form.model_method === "manual" && !s.image_only
    readonly property bool needsPackages: s.page === "models" && offlineSelected && s.offline.models === 0 && s.form.model_dirs.length === 0
    // The first install sets up the environment alone (12-18): two steps, Runtime then Install. The other ways in
    // (an existing folder, the offline environment, model folders) keep the model step between them.
    readonly property bool envOnly: !!s.env_only_steps
    readonly property var stepNames: envOnly ? [t("Runtime", "环境"), t("Install", "安装")] : [t("Runtime", "环境"), t("Models", "模型"), t("Install", "安装")]
    readonly property int step: s.page === "comfy" ? 0 : s.page === "models" && !envOnly ? 1 : stepNames.length - 1
    property string previousPage: ""
    property bool errorDetailsOpen: false
    property string previousFailureKey: ""
    property string previousError: ""
    // The interface text for a pair, the rule of web/i18n.js: English and Simplified Chinese are the text written here;
    // another language reads its file (the entry for both, then for the English, then the English itself). {name}
    // placeholders are filled from values. A binding through t() follows the language and its file, not every state change.
    readonly property string uiLanguage: s.ui_language || (s.zh ? "zh-Hans" : "en")
    // A language besides English and Chinese: its Settings row is named Language too, for whoever cannot read it.
    readonly property bool languageFromFile: ["en", "zh-Hans", "zh-Hant"].indexOf(uiLanguage) < 0
    // The release notes are written in English and Chinese: any other language says so over those it has no words for.
    readonly property bool notesInEnglish: !s.notes_zh && uiLanguage !== "en"
    readonly property var catalog: backend.catalog
    function fill(text, values) {
        return values ? String(text).replace(/\{(\w+)\}/g, (whole, name) => Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : whole) : text
    }
    // A button's name quoted in a sentence ("Connect again", “重新连接”, 「重新連線」, «Подключить снова», „Erneut verbinden“, „Połącz ponownie”)
    // is never split over two lines: on screen only, its spaces become no-break spaces, and word joiners go between
    // Chinese or Japanese characters (Korean, like the languages written with spaces, needs only the no-break spaces).
    // The language files and anything copied keep the plain text. Only the quotation marks are read, in any language; a
    // long quotation (a sentence, a path) is left as it is, so it can still wrap inside a narrow window.
    function holdNames(text) {
        const ideograph = c => { const n = c.codePointAt(0); return n >= 0x2e80 && n <= 0x9fff || n >= 0xf900 && n <= 0xfaff || n >= 0x20000 }
        const hold = name => {
            const chars = Array.from(name.replace(/ /g, "\u00a0"))
            return chars.map((c, i) => i && (ideograph(c) || ideograph(chars[i - 1])) ? "\u2060" + c : c).join("")
        }
        return String(text ?? "").replace(/"([^"\n]{1,32})"|“([^“”\n]{1,32})”|「([^「」\n]{1,32})」|『([^『』\n]{1,32})』|«([^«»\n]{1,32})»|„([^„“”\n]{1,32})[“”]/g,
            function (whole, a, b, c, d, e, f) {
                const name = a ?? b ?? c ?? d ?? e ?? f
                return whole.slice(0, whole.length - name.length - 1) + hold(name) + whole.slice(-1)
            })
    }
    // Russian, Ukrainian and Polish: a one- or two-letter preposition, conjunction or negation stays on the line of the word after
    // it (the page's SHORT_WORDS in web/i18n.js). Done where the text is shown; the language files keep plain spaces.
    readonly property var shortWords: ({
        ru: ["в", "во", "к", "ко", "с", "со", "о", "об", "от", "до", "по", "за", "на", "из", "у", "и", "а", "но", "да", "не", "ни"],
        uk: ["в", "у", "з", "із", "зі", "о", "до", "на", "по", "за", "від", "і", "й", "а", "та", "чи", "не", "ні"],
        pl: ["a", "i", "o", "u", "w", "z", "we", "ze", "do", "na", "po", "od", "za"]
    })
    function holdShortWords(text, language) {
        const words = shortWords[String(language || uiLanguage).split("-")[0]]
        if (!words) return text
        const list = words.slice().sort((a, b) => b.length - a.length).join("|")
        const pattern = new RegExp("(^|[^A-Za-z0-9\u00c0-\u024f\u0400-\u04ff\u2019'\-])(" + list + ") ", "gi")
        let out = String(text ?? ""), before
        // Two short words in a row ("и в") are joined one pass at a time.
        do { before = out; out = out.replace(pattern, function (whole, lead, word) { return lead + word + "\u00a0" }) } while (out !== before)
        return out
    }
    // Whether words fit beside a button in a row of the given width: every word whole on its line and the words in at most
    // two lines (ideographs break between characters). The row's button goes under the words otherwise.
    FontMetrics { id: bodyMetrics; font.family: backend.fontFamily; font.pixelSize: theme.body }
    FontMetrics { id: microMetrics; font.family: backend.fontFamily; font.pixelSize: theme.micro }
    function fitsBeside(room, title, note) {
        if (room <= 0) return false
        const ideographs = /[\u2e80-\u9fff\uf900-\ufaff]/
        const fits = (text, metrics) => {
            const words = String(text || "").split(/[ \t\n]+/).filter(w => w)
            for (const word of words) {
                const widest = ideographs.test(word) ? Math.max(...Array.from(word).map(c => metrics.advanceWidth(c))) : metrics.advanceWidth(word)
                if (widest > room) return false
            }
            return metrics.advanceWidth(String(text || "")) <= room * 2
        }
        return fits(title, bodyMetrics) && fits(note, microMetrics)
    }
    // The whole report is packed first and read here; the save dialog comes after.
    property var reportFiles: []
    property var reportShown: ({text: true, lines: [], summary: []})
    property int reportIndex: -1
    property string reportView: "summary"
    // A narrow window shows the list and one file in turn.
    property bool reportReading: false
    readonly property string reportState: s.report.status
    onReportStateChanged: followReport()
    function startReportExport() {
        reportFiles = []; reportIndex = -1; reportReading = false; reportView = "summary"
        reportShown = {text: true, lines: [], summary: []}
        reportPreview.open()
        backend.draftReport()
        followReport()
    }
    function followReport() {
        if (!reportPreview.visible) return
        // A report that could not be packed is explained where export errors always are.
        if (s.report.status === "error" && !reportFiles.length) { reportPreview.close(); return }
        if (s.report.status !== "ready" || reportFiles.length) return
        reportFiles = backend.reportFiles()
        showReportFile(0)
    }
    function showReportFile(index) {
        if (index < 0 || index >= reportFiles.length) return
        reportIndex = index
        reportView = "summary"
        reportShown = backend.reportFile(reportFiles[index].name)
    }
    function fileSize(n) {
        return n < 1048576 ? (n < 1024 ? n + " B" : Math.round(n / 1024) + " KB") : bytes(n)
    }
    function deviceChangeSentence() {
        if (!s.device_change) return ""
        return s.device_change.before
            ? t("The graphics card has changed (was {old}, now {new}), and some installed model files do not suit it. Check again to get files that suit the new card.",
                "显卡已更换（原来是 {old}，现在是 {new}），已安装的部分模型文件不适合这张显卡。请重新检查，换成适合的文件。", {old: s.device_change.before, new: s.device_change.after})
            : t("The graphics card has changed (now {new}), and some installed model files do not suit it. Check again to get files that suit the new card.",
                "显卡已更换（现在是 {new}），已安装的部分模型文件不适合这张显卡。请重新检查，换成适合的文件。", {new: s.device_change.after})
    }
    // The version row whose key was pressed and waits for the second press ("back" or "earlier"), and the one confirmed last.
    property string confirmingWay: ""
    property string askedWay: "back"
    readonly property bool versionSwitching: !!(s.version_switch && (s.version_switch.phase === "downloading" || s.version_switch.phase === "working"))
    Timer { id: confirmReset; interval: 30000; onTriggered: confirmingWay = "" }
    // Why a way back did not work, only where the reason is known. Each can be tried again; one of no known reason that
    // failed again can be reported as well.
    function backFailure(way) {
        const move = s.version_switch
        if (!move || move.phase !== "failed" || (move.direction || "back") !== way) return null
        const names = {version: move.version || "", current: currentRelease.product_version || ""}
        if (move.reason === "disk" && move.need > move.free)
            return {text: t("Disk full: needs {need} GB, {free} GB free", "硬盘空间不足：需要 {need} GB，可用 {free} GB",
                                         {need: (Math.ceil(move.need / 1e8) / 10).toFixed(1), free: (Math.floor(move.free / 1e8) / 10).toFixed(1)})}
        // These pass by themselves (a check for updates or a download under way, room to be made): the same press works later.
        if (move.reason === "busy" || move.reason === "downloads_running" || move.reason === "disk")
            return {text: t("Could not go back. Try again.", "没有退回成功，请重试。")}
        if (move.reason === "network")
            return {text: t("{version} did not finish downloading. Check the network, then try again.", "{version} 没有下载完，请检查网络后重试。", names)}
        if (move.reason === "security")
            return {text: t("The system or security software blocked {version}. Allow FreeVideo there, then try again.", "{version} 被系统或安全软件拦住了。请先在安全软件中允许 FreeVideo，再重试。", names)}
        // The file's own cause, worded by the session (_version_switch_view).
        if (move.reason === "in-use" || move.reason === "denied") return {text: move.text}
        // The report names the reason only as a short word: a longer one can hold a folder of this computer.
        const word = /^[A-Za-z_-]{1,40}$/.test(move.reason || "") ? move.reason : "other"
        return {report: move.tries > 1 ? (move.version || "") + ": " + word : "", text: move.text ? move.text : names.current ? t("Could not go back. This is still {current}.", "没有退回成功，现在仍是 {current}。", names)
                                                            : t("Could not go back.", "没有退回成功。")}
    }
    function t(en, zh, values) {
        return holdShortWords(holdNames(translated(en, zh, values)))
    }
    function translated(english, chinese, values) {
        if (uiLanguage === "zh-Hans") return fill(chinese, values)
        if (uiLanguage === "en") return fill(english, values)
        const own = key => catalog && typeof catalog[key] === "string" ? catalog[key] : null
        // A file whose fallback is zh-Hans (Traditional Chinese) shows text it does not hold as the code's Simplified
        // Chinese in its own characters, not as English (web/i18n.js lookup).
        const missing = () => catalog && catalog._meta && catalog._meta.fallback === "zh-Hans" ? fromSimplified(chinese) : english
        return fill(own(english + "\u241f" + chinese) ?? own(english) ?? missing(), values)
    }
    // Simplified Chinese in the characters of the language file's _meta.chars (pairs of a Simplified character and the
    // one it becomes). The table follows the file (computed when it changes); reading it never writes a property, so the
    // texts that call t() in their bindings do not loop.
    readonly property var charTable: {
        const pairs = Array.from(String(catalog && catalog._meta && catalog._meta.chars || ""))
        const table = {}
        for (let i = 0; i + 1 < pairs.length; i += 2) table[pairs[i]] = pairs[i + 1]
        return table
    }
    function fromSimplified(text) {
        const table = charTable
        return Array.from(String(text)).map(ch => Object.prototype.hasOwnProperty.call(table, ch) ? table[ch] : ch).join("")
    }
    function releaseVersion(value) { return value && value.product_version ? "v" + value.product_version : value && value.version || "—" }
    // The notes of a version in the interface language when the language file holds every sentence of them (web/i18n.js
    // notesHeld), else null: they are never half in one language and half in English.
    function notesHeld(value) {
        const written = value && value.release_notes
        if (!catalog || s.notes_zh || !written || written.en.changes.length !== written.zh.changes.length) return null
        const lines = side => [side.summary].concat(Array.from(side.changes))
        const zh = lines(written.zh), own = key => typeof catalog[key] === "string" ? catalog[key] : null
        const words = lines(written.en).map((line, i) => own(line + "\u241f" + zh[i]) ?? own(line))
        if (!words.every(Boolean)) return null
        const shown = words.map(line => holdShortWords(holdNames(line)))
        return {summary: shown[0], changes: shown.slice(1)}
    }
    function notesOf(value) { return notesHeld(value) || (value && value.release_notes ? value.release_notes[s.notes_zh ? "zh" : "en"] : null) }
    function releaseSummary(value) { const notes = notesOf(value); return notes ? notes.summary : "" }
    readonly property var currentRelease: s.update.current_release || {version: s.update.current}
    readonly property var engineRelease: s.update.engine_release || {}
    readonly property string engineBuild: engineRelease.version || s.update.installed || ""
    readonly property string engineVersion: releaseVersion({product_version: engineRelease.product_version, version: engineBuild})
    readonly property bool separateVersions: !!currentRelease.product_version && !!engineRelease.product_version && currentRelease.product_version !== engineRelease.product_version
    // One line for the current step: the installer's text when it has one (a download and its size,
    // a resumed download, a check), else the step's own detail (keeping the original file), else nothing.
    // The line under the bar adds to the title; it does not say the title again.
    readonly property string stepText: {
        const line = s.progress_text || s.detail || "", head = s.overall.label || ""
        const text = head && line.indexOf(head) === 0 && line.length > head.length ? line.slice(head.length).replace(/^\s*[·:：]\s*/, "") : line
        // "0.2 / 21.3 GB 1%": a download line carries its percentage.
        const part = fraction(s.progress)
        return text && part >= 0 && /\d\s*(GB|MB|KB|TB)/.test(text) && text.indexOf("%") < 0 ? text + " " + Math.floor(part * 100) + "%" : text
    }
    // While something downloads, the installer gives the seconds left from its bytes and speed; nothing otherwise.
    readonly property string remainingText: !number(s.remaining_seconds) || s.remaining_seconds <= 0 ? ""
        : s.remaining_seconds < 60 ? t("Less than a minute left", "预计还需不到 1 分钟")
        : t("About {minutes}\u00a0min left", "预计还需约 {minutes}\u00a0分钟", {minutes: Math.round(s.remaining_seconds / 60)})
    readonly property var availableRelease: s.update.candidate || (s.update.engine ? currentRelease : null)
    readonly property var availableEarlier: s.update.candidate ? (s.update.candidate_earlier || []) : s.update.engine ? (s.update.engine_earlier || []) : []
    function sourceName(value) { return ({"auto": t("Automatic", "自动选择"), "official": "Hugging Face", "hf-mirror": t("HF Mirror", "HF 镜像"), "modelscope": t("ModelScope", "魔搭")})[value] || value }
    // A source line wraps inside the host, after the host or the route, after a comma, or before
    // the time, and an English reason also between words. Qt text has no keep-all or nowrap span,
    // so word joiners and no-break spaces hold the rest.
    function sourceLines(value) {
        function hold(part, spaces) {
            var out = "", prev = ""
            for (var c of part) {
                if (prev && prev !== "，" && prev !== "," && (spaces || !/\s/.test(prev + c)))
                    out += "\u2060"
                out += spaces && c === " " ? "\u00a0" : c; prev = c
            }
            return out
        }
        return (value || "").split("\n").map(function (line) {
            var m = /^(.*? · )([^:：]*([:：]))( ?)(.*?)( ?)([（(][\d.]+ ?(?:秒|s)[)）])?$/.exec(line)
            return m ? m[1] + hold(m[2], true) + m[4] + hold(m[5], m[3] === "：") + m[6] + hold(m[7] || "", true) : line
        }).join("\n")
    }
    function number(n) { return typeof n === "number" && isFinite(n) }
    function fraction(row) { return row && number(row.total) && row.total > 0 && number(row.done) && row.done <= row.total ? row.done / row.total : -1 }
    function gb(n) { return n >= 1e9 ? (n / 1e9).toFixed(1) + "\u00a0GB" : Math.max(1, Math.round(n / 1e6)) + "\u00a0MB" }
    // "6.0 GB · about 12 min"; the time only when a real download speed has been measured.
    function sizeAndTime(n, rate) {
        var size = gb(n), speed = rate > 0 ? rate : s.bytes_per_second
        if (!(speed > 0) || !(n > 0)) return size
        var seconds = n / speed, minutes = Math.ceil(seconds / 60)
        return size + " · " + (seconds >= 60 ? t("about {minutes} min", "约 {minutes} 分钟", {minutes: minutes}) : t("under 1 min", "不到 1 分钟"))
    }
    // The home-page line for the prompt model: the suggestion, then progress, a pause or the reason it stopped.
    function promptModelLine() {
        var m = s.prompt_model, total = gb(m.total_bytes), done = gb(m.downloaded_bytes)
        if (m.busy) {
            var rate = m.install.bytes_per_second, left = m.total_bytes - m.install.done
            var more = rate > 0 || s.bytes_per_second > 0 ? sizeAndTime(left, rate).split(" · ")[1] : ""
            return t("Downloading the prompt enhancer model · {done} / {total}", "正在下载提示词增强模型 · {done} / {total}", {done: gb(m.install.done), total: total}) + (more ? " · " + more : "")
        }
        if (m.checking) return t("Checking the prompt enhancer model…", "正在检查提示词增强模型…")
        if (m.failure) return m.failure
        if (m.install.state === "cancelled") return t("Prompt enhancer model download paused · {done} / {total}", "提示词增强模型下载已暂停 · {done} / {total}", {done: done, total: total})
        return t("You can also download the prompt enhancer model ({size}) to refine prompts before generating.", "可以再下载提示词增强模型（{size}），生成前会自动完善提示词。",
                 {size: sizeAndTime(m.total_bytes).replace(" · ", t(", ", "，"))})
    }
    // The Fast download's size as the editor writes it (app/src/studio/limits/fastPack.ts size): decimal, 1e9 per GB.
    function fastSize(n) { return n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.max(0, Math.round((n || 0) / 1e6)) + " MB" }
    function bytes(n) {
        // Decimal units everywhere, as Finder counts: 1.26 TB, 64.4 GB, one decimal below a terabyte.
        var units = [[1e12, " TB", 2], [1e9, " GB", 1], [1e6, " MB", 1]]
        for (var i = 0; i < units.length; i++)
            if (n >= units[i][0]) return parseFloat((n/units[i][0]).toFixed(units[i][2])) + units[i][1]
        return Math.round(n/1e3) + " KB"
    }
    readonly property var disk: s.disk || null
    readonly property var diskChoices: disk ? disk.others : []
    readonly property var bestDisk: diskChoices.filter(function(d) { return d.enough })[0] || null
    property bool diskDialogOpen: false
    // Why a disk cannot be used, also for the models the acceleration page saves elsewhere; "" for a word it does not know.
    function diskProblem(problem, name) {
        var named = {name: name}
        if (problem === "fat32") return t("This disk is formatted as FAT32, which cannot hold model files larger than 4 GB. Choose another disk.", "这块磁盘的格式是 FAT32，放不下 4 GB 以上的模型文件。请换一块磁盘。")
        if (problem === "disconnected") return t("\"{name}\" is not connected. Connect it to continue.", "“{name}”没有连接，请接上这块硬盘。", named)
        if (problem === "read-only") return t("\"{name}\" is read-only. Choose another disk.", "“{name}” 不能写入，请换一块硬盘。", named)
        return ""
    }
    function diskLine() {
        var d = disk
        if (!d) return ""
        var named = {name: d.name, free: d.free, need: d.need}
        if (diskProblem(d.problem, d.name)) return diskProblem(d.problem, d.name)
        if (d.problem === "exfat") return t("\"{name}\" can't hold FreeVideo. Choose another disk.", "“{name}” 不能安装 FreeVideo，请换一块硬盘。", named)
        if (d.short) return t("\"{name}\" has {free} available; this installation needs about {need}.", "“{name}”可用 {free}，这次安装需要约 {need}。", named)
        return t("{name} · {free} available", "{name} · 可用 {free}", named)
            + (d.need ? t(" · about {size} needed", " · 需要约 {size}", {size: d.need}) : "")
    }
    // The label before diskLine() when the line states the disk rather than a problem.
    function diskLabel() { return disk && !disk.problem && !disk.short ? t("Disk:", "所在硬盘：") : "" }
    // On a Mac, a disk problem is fixed by choosing another disk, not by reporting a fault.
    // Not a fault: a video is still generating, and the one way on is Retry installation.
    // A report carries the plain text: the marks holdNames adds on screen never reach an issue form or its link.
    function plainText(text) { return String(text ?? "").replace(/\u2060/g, "").replace(/\u00a0/g, " ") }
    function reportOpened(error, title) { return s.report_opened === plainText(error) + "\u0001" + plainText(title) }
    function versionIncompleteTitle() {
        return s.failure.version
            ? t("The files of {version} are incomplete, so FreeVideo cannot switch to it", "{version} 的文件不完整，无法切换到这个版本", {version: s.failure.version})
            : t("The files of that version are incomplete, so FreeVideo cannot switch to it", "这个版本的文件不完整，无法切换过去")
    }
    readonly property bool notAFault: s.failure.kind === "setup-busy" || s.failure.kind === "update-busy" || s.failure.kind === "busy" || s.failure.kind === "version-incomplete"
    // A stopped installation is no fault either, but it keeps "Export report" and its button resumes.
    readonly property bool setupStopped: s.failure.kind === "setup-stopped" || s.failure.kind === "setup-stopped-session"
    // The first installation went away and nobody stopped it: as calm as a stop, and the report is asked for.
    readonly property bool setupInterrupted: s.failure.kind === "setup-interrupted"
    // No NVIDIA card, or one below the supported generation: a report cannot change it, so no "Report a problem" (the
    // export stays). Driver problems keep it.
    readonly property bool unsupportedGpu: s.failure.kind === "gpu-vendor" || s.failure.kind === "gpu-architecture"
    // #1479: a driver that is too old is fixed on NVIDIA's page, and the card checks again by itself when the window comes
    // back; a card whose memory holds no video cannot be helped by retrying. Neither has the retry key.
    function openDriverPage() { backend.link(uiLanguage.indexOf("zh") === 0 ? "https://www.nvidia.cn/Download/index.aspx?lang=cn" : "https://www.nvidia.com/Download/index.aspx") }
    function openRuntimePage() { backend.link("https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist") }
    readonly property bool driverCard: !!s.retry_kind && s.failure.kind === "gpu-driver-old"
    readonly property bool noRetryCard: !!s.retry_kind && (s.failure.kind === "gpu-memory" && !s.card_fits || s.failure.kind === "gpu-driver-old")
    // No card here can make a video: a calm page that says what the computer has and what FreeVideo needs, with nothing to
    // install and nothing to retry (graphics_card.py).
    readonly property var low: s.card_unfit || null
    readonly property bool lowMemory: !!low && low.kind === "gpu-memory"
    readonly property var lowRows: !low ? [] : [
        lowMemory ? [t("This computer", "这台电脑"), t("{n} GB of graphics memory", "{n} GB 显存", {n: low.gb}), low.name] : [t("This computer", "这台电脑"), low.name, ""],
        [lowMemory ? t("Recommended", "建议") : t("Minimum", "最低需要"), lowMemory ? t("{n} GB of graphics memory", "{n} GB 显存", {n: 8}) : t("RTX 30 series or newer", "RTX 30 系列或更新的显卡"), ""]]
    readonly property bool diskFailure: s.failure.kind === "disk-missing" || !!disk && (s.failure.kind || "").indexOf("disk") === 0
    // The update asked for was taken back: one plain sentence, nothing to retry, download or report.
    readonly property bool updateWithdrawn: s.update.withdrawn === true && !s.update.candidate
    onUpdateWithdrawnChanged: if (updateWithdrawn) manualUpdate = true     // also when it was asked for from the banner, which is gone now
    readonly property bool updateOffered: s.update.engine || (!!s.update.candidate && ["available", "downloading", "ready", "error", "cancelled"].indexOf(s.update.status) >= 0)
    // An engine update needs no download; offer it as the way to launch.
    // A card whose way out is the user's own step (open a newer launcher, move a file) marks itself manual:
    // retrying first cannot help, so it is not the primary action.
    readonly property bool manualFailure: !!s.retry_kind && s.failure.manual === true
    // The card asks for the environment package: its own button is the one that leads on.
    readonly property bool restoreAsked: s.failure.kind === "offline-files" && !s.repair_offered
    // The crowded model folder card's own button leads; the footer's retry stays, as a secondary button, for after the folder
    // was removed. A package's own folder offline has no button on the card: there the footer's retry leads.
    readonly property bool crowdedFolderCard: s.failure.kind === "model-folder-crowded" && (!s.failure.offline || !!s.failure.removable)
    readonly property bool crowdedFolderNoButtons: s.failure.kind === "model-folder-crowded" && !!s.failure.offline && !s.failure.removable
    readonly property bool updateStartRefused: s.failure.kind === "update-start-blocked" && ["threat", "policy", "smart-app-control"].indexOf(s.failure.reason) >= 0
    // The graphics card was replaced and some installed model files suit another kind of card: starting still works, generating would fail.
    readonly property bool deviceCheck: s.page === "launcher" && !!s.device_change && s.status !== "open" && s.status !== "failed" && s.status !== "restart-required" && !s.error && !s.busy
    readonly property bool updateFirst: s.page === "launcher" && s.update.engine && !s.update.phase && !s.busy && s.status !== "open" && s.status !== "restart-required" && !s.needs_consent && !s.repair_offered
    function percent(row) { return row && row.total ? Math.floor(100 * row.done / row.total) + "%" : "" }
    readonly property var upgrade: s.model_upgrade || ({})
    // On a GPU where FP8 is the faster arithmetic the move is offered for the Fast level only, and other levels get about 5%
    // slower: the card never calls that model faster, and its button switches rather than upgrades.
    readonly property bool upgradeForFast: upgrade.purpose === "fast-level"
    // The check after a model switch (no video running, nobody holding it): the status card, its line and the corner all say so.
    readonly property bool checkingNewModel: upgradeForFast && (upgrade.status === "downloaded" || upgrade.status === "switching")
        && !upgrade.video_running && !upgrade.held && upgrade.waiting !== "comfy"
    // That switch, not yet started, is an option like the image models: a quiet card (fastModelCard), never the
    // highlighted card at the top, which a fresh installation would otherwise open with. Once started it shows there.
    readonly property bool fastModelAsked: upgradeForFast && (upgrade.status === "available" || upgrade.status === "low-disk")
    readonly property bool fastModelOffer: fastModelAsked && !backend.accelShown        // the acceleration page fetches what the level needs
    // A model that was installed beside the one in use, and that nothing uses, is only offered in Settings; with an old model
    // beside it the words are those for any unused files.
    readonly property bool unusedBeside: !!upgrade.beside && upgrade.beside.length > 0
    readonly property bool oldModelOnly: upgrade.in_use === "int8_convrot" && !unusedBeside
    readonly property bool upgradeShown: !upgrade.dismissed && !fastModelAsked
                                         && (!unusedBeside || upgrade.status === "failed" || !!upgrade.variants && upgrade.variants.length > 0)
                                         && ["available", "low-disk", "downloading", "downloaded", "switching", "releasing", "releasable", "complete", "failed"].indexOf(upgrade.status) >= 0
    function upgradeHeadline() {
        var u = upgrade
        if (u.status === "available") return upgradeForFast ? t("The Fast level needs a different model", "极速档需要更换模型")
                                                            : t("A faster model is available for your GPU", "有适合这张显卡的更快模型")
        if (u.status === "low-disk") return upgradeForFast ? t("Not enough disk space to switch models", "磁盘空间不够，暂时无法更换模型")
                                                           : t("Not enough disk space for the faster model", "磁盘空间不够，暂时无法升级到更快的模型")
        if (u.status === "downloading") return upgradeForFast ? t("Downloading the new model", "正在下载新模型") : t("Downloading the faster model", "正在下载更快的模型")
        if (u.status === "downloaded" && u.waiting === "comfy") return t("Switching after FreeVideo is closed", "关闭 FreeVideo 后切换")
        if (u.status === "downloaded" && u.held) return t("Switching once you resume the queue and it finishes", "队列继续并完成后切换")
        // "When the queue finishes" only while something is running; otherwise the switch starts now, and the card says what
        // it says while switching.
        if (u.status === "downloaded" && u.video_running) return upgradeForFast ? t("New model downloaded", "新模型已下载") : t("Switching when the queue finishes", "队列全部完成后切换")
        if (upgradeForFast && (u.status === "downloaded" || u.status === "switching")) return t("Checking the new model", "正在检查新模型")
        if (u.status === "downloaded" || u.status === "switching") return upgradeForFast ? t("Switching models", "正在切换模型")
                                                                                         : t("Switching to the faster model", "正在切换到更快的模型")
        if (u.status === "releasing" && unusedBeside) return t("Deleting…", "正在删除…")
        if (u.status === "releasing") return u.waiting ? (u.video_running ? t("Removing the old model after the current video", "当前视频完成后删除旧模型")
                                                                      : t("The old model is removed after your next video is done.", "旧模型会在下一个视频生成完成后删除。"))
                                                  : t("Removing the old model", "正在删除旧模型")
        if (u.status === "releasable") return oldModelOnly ? t("The old model is still on disk", "旧模型仍占用磁盘空间")
                                                                           : t("Some model files are not in use", "部分模型文件没在使用")
        if (u.status === "complete" && u.in_use) return oldModelOnly ? t("The old model was removed", "旧模型已删除")
                                                                             : t("Unused model files were removed", "没在使用的模型文件已删除")
        if (u.status === "complete") return upgradeForFast ? t("Switched to the new model", "已换用新模型") : t("Upgraded to the faster model", "已升级到更快的模型")
        if (u.status === "failed" && u.step === "release" && unusedBeside) return t("Could not delete. Try again.", "未能删除，请重试。")
        if (u.status === "failed") return u.step === "release" ? t("The old model could not be removed", "未能删除旧模型")
                                          : upgradeForFast ? t("The model switch stopped", "更换模型未完成") : t("The upgrade stopped", "升级未完成")
        return ""
    }
    function upgradeBlocker(code) {
        if (code === "prepared-folder-redirected") return t("The model folder is linked to another location, and FreeVideo never deletes through a link.", "模型文件夹被链接到了别的位置，FreeVideo 不会通过链接删除文件。")
        if (code === "unexpected-active-variant") return upgradeForFast ? t("The new model is not in use, so the old model is kept.", "没有在用新模型，旧模型保留。")
                                                                        : t("The faster model is not in use, so the old model is kept.", "没有在用更快的模型，旧模型保留。")
        if (code === "active-variant-incomplete") return upgradeForFast ? t("The new model's files are incomplete, so the old model is kept.", "新模型文件不完整，旧模型保留。")
                                                                        : t("The faster model's files are incomplete, so the old model is kept.", "更快的模型文件不完整，旧模型保留。")
        return t("The model in use is not a standard FreeVideo model, so nothing was deleted.", "当前使用的模型不是标准安装的模型，为安全起见没有删除任何文件。")
    }
    function upgradeCause(code, step) {
        if (code === "disk") return t("There is not enough free disk space for the model files. Free some space first.", "磁盘可用空间不足以存放模型文件。请先腾出空间。")
        if (code === "network") return t("The model download lost its connection. Check the network first.", "模型下载时网络连接中断。请先检查网络。")
        if (step === "switch") return upgradeForFast ? t("The switch to the new model did not finish.", "切换到新模型未完成。")
                                                     : t("The switch to the faster model did not finish.", "切换到更快的模型未完成。")
        return t("The model download did not finish.", "模型下载未完成。")
    }
    function upgradeReportText() {
        // A failed upgrade reports the whole failure, including the step log, not only the first line shown on the card.
        return upgrade.status === "failed" && upgrade.error ? upgrade.error : upgradeExplanation()
    }
    function upgradeExplanation() {
        var u = upgrade
        var lora = u.lora_variants && u.lora_variants.length
        var speed = u.architecture === "ampere" ? t("about twice as fast on this GPU", "在这张显卡上预计快约 2 倍")
                                                 : t("about 10–30% faster on this GPU", "在这张显卡上预计快约 10–30%")
        if (u.status === "available" && upgradeForFast)
            return (u.resized ? t("Download size updated. ", "下载量已更新。") : "")
                + t("With the model that supports Fast, you can use the Fast level; on this GPU, the other levels are about 6–8% slower. It downloads about {size}",
                    "换用支持极速档的模型后，就可以使用极速档；在这张显卡上，其他档位约慢 6–8%。需要下载约 {size}", {size: bytes(u.download_bytes)})
                + (lora ? t("; the old model stays so your LoRAs keep working, and no space is freed.", "；为了继续使用已有的 LoRA，旧模型会保留，空间不会释放。")
                        : t(", then removes the old model to free about {size}.", "，完成后删除旧模型，释放约 {size}。", {size: bytes(u.release_bytes)}))
                + (u.fast_bytes ? t(" The first time you use Fast, about {fast} more is downloaded.", "首次使用极速档时，还需另外下载约 {fast}。", {fast: fastSize(u.fast_bytes)}) : "")
                + t(" You can keep generating while it downloads; once it is downloaded the new model is checked, and generation is unavailable during the check.",
                    "下载期间可以继续生成；下载完成后会检查新模型，检查期间暂时不能生成。")
        if (u.status === "available")
            return (u.resized ? t("Download size updated. ", "下载量已更新。") : "")
                + t("The faster model is {speed} and closer to the original quality. It downloads {size}", "更快的模型{speed}，画质也更接近原版。需要下载约 {size}",
                    {speed: speed, size: bytes(u.download_bytes)})
                + (lora ? t("; the old model stays so your LoRAs keep working, and no space is freed.", "；为了继续使用已有的 LoRA，旧模型会保留，空间不会释放。")
                        : t(", then removes the old model and frees about {size}.", "，完成后删除旧模型，释放约 {size}。", {size: bytes(u.release_bytes)}))
                + t(" You can keep generating while it downloads.", "下载期间可以继续生成。")
        if (u.status === "low-disk")
            return t("It needs about {required} free; {free} is free.", "需要约 {required} 可用空间，当前仅剩 {free}。",
                     {required: bytes(u.required_bytes), free: bytes(u.free_bytes)})
        if (u.status === "downloading")
            return u.progress && u.progress.unit === "bytes" && u.progress.total ? t("{done} / {total} · you can keep generating", "{done} / {total} · 可以继续生成", {done: bytes(u.progress.done), total: bytes(u.progress.total)})
                                                                                   : t("Checking the download…", "正在检查下载内容…")
        if (u.status === "downloaded" && u.waiting === "comfy")
            return t("FreeVideo was not started by the launcher, so it cannot be restarted automatically. Once it is closed, the switch starts; until then the current model keeps working.",
                     "FreeVideo 不是由启动器启动的，无法自动重启。关闭后会自动开始切换，在此之前当前模型照常可用。")
        if (u.status === "downloaded" && u.held)
            return upgradeForFast ? t("The new model is ready. The queue is paused; FreeVideo switches to it after you resume the queue and it finishes.", "新模型已下载好。队列已暂停，继续队列并全部完成后自动切换。")
                                  : t("The faster model is ready. The queue is paused; FreeVideo switches to it after you resume the queue and it finishes.", "更快的模型已下载好。队列已暂停，继续队列并全部完成后自动切换。")
        if (upgradeForFast && u.status === "downloaded" && u.video_running)
            return t("The check starts when the queue finishes.", "队列全部完成后开始检查。")
        if (upgradeForFast && (u.status === "downloaded" || u.status === "switching"))
            return (u.check && u.check.total ? t("{done} / {total} · ", "{done} / {total} · ", {done: u.check.done || 0, total: u.check.total}) : "")
                + t("Generation is unavailable during the check.", "检查期间暂时不能生成。")
        if (u.status === "downloaded" || u.status === "switching")
            return t("Generation pauses for about 2 minutes during the switch; settings and videos are kept.", "切换期间暂停生成约 2 分钟，设置和视频会保留。")
        if (u.status === "releasable" && oldModelOnly)
            return upgradeForFast ? t("FreeVideo now uses the new model. Removing the old model frees about {size}; only its own files are removed.",
                                      "FreeVideo 已在使用新模型。删除旧模型可释放约 {size}，只删除旧模型自己的文件。", {size: bytes(u.release_bytes)})
                                  : t("FreeVideo now uses the faster model. Removing the old model frees about {size}; only its own files are removed.",
                                      "FreeVideo 已在使用更快的模型。删除旧模型可释放约 {size}，只删除旧模型自己的文件。", {size: bytes(u.release_bytes)})
        if (u.status === "releasable")
            return t("Removing unused model files frees about {size}; the model in use is not touched.", "删除未使用的模型文件可释放约 {size}，正在使用的模型不受影响。",
                     {size: bytes(u.release_bytes)})
        if (unusedBeside && (u.status === "releasing" || u.status === "failed")) return ""
        if (u.status === "releasing") return t("Only the old model's own files are removed.", "只删除旧模型自己的文件。")
        if (u.status === "complete")
            return (u.released_bytes ? t("Freed {size}.", "已释放 {size}。", {size: bytes(u.released_bytes)}) : "")
                + (lora ? t(" The old model stays for your fused LoRAs.", "旧模型为需要合并的 LoRA 保留。") : "")
        if (u.status === "failed")
            // A removal that failed is said by the title; the words go on to what is kept.
            return (u.blockers && u.blockers.length ? upgradeBlocker(u.blockers[0]) + t(" ", "")
                    : u.step === "release" && u.cause !== "disk" && u.cause !== "network" ? "" : upgradeCause(u.cause, u.step) + "\n")
                + (u.step === "release" ? (upgradeForFast ? t("The new model is in use; the old model files are kept for now.", "FreeVideo 已在使用新模型，旧模型文件暂时保留。")
                                                          : t("The faster model is in use; the old model files are kept for now.", "FreeVideo 已在使用更快的模型，旧模型文件暂时保留。"))
                   : u.step === "switch" && !u.kept ? t("The previous model's files are all kept. Try again on the Installation page; if it cannot finish, the previous model is restored.", "原来的模型文件均已保留，请到“安装”页重试；无法完成时会恢复原来的模型。")
                   : t("Your previous model is unchanged and still works. Select \"Try again\", or report a problem.", "原来的模型没有变化，可以继续使用。可以点“重试”，或提交问题。"))
        return ""
    }
    // Which sets would download it again: the ready-made ones by their word on the acceleration page, the saved ones by name.
    function unusedModelText() {
        var ready = {light: t("Recommended · Light", "推荐 · 轻量"), fast: t("Faster", "更快"), original: t("Original", "原版")}
        var names = (upgrade.sets || []).map(function(set) { return set.name || ready[set.id] || "" }).filter(function(name) { return name })
        var freed = t("Frees about {size}.", "可释放约 {size}。", {size: bytes(upgrade.release_bytes || 0)})
        if (names.length === 0) return freed
        // Chinese counts all of them, the other languages those beside the one that is named.
        return freed + t(" ", "") + (names.length === 1
            ? t("\"{name}\" uses it; choosing it later downloads it again.", "“{name}”要用到它，以后选用时会重新下载。", {name: names[0]})
            : names.length === 2
            ? t("\"{name}\" and \"{other}\" use it; choosing them later downloads it again.", "“{name}”和“{other}”要用到它，以后选用时会重新下载。", {name: names[0], other: names[1]})
            : t("\"{name}\" and {n} more use it; choosing them later downloads it again.", "“{name}”等 {n} 套要用到它，以后选用时会重新下载。",
                {name: names[0], n: names.length - (uiLanguage.indexOf("zh") === 0 ? 0 : 1)}))
    }
    // The update waits for the queue to empty, which a paused queue does only after a resume.
    function heldUpdateText() {
        return t("The queue is paused. The update installs after you resume it and it finishes.", "队列已暂停，继续并完成后更新。")
    }
    // The update waits for the model download to stop, which takes longer while a large file is checked.
    function downloadStopText() {
        return t("What was downloaded is kept, and the download goes on after the update.", "已下载的部分会保留，更新后接着下载。")
    }
    function updateHeadline() {
        var phase = s.update.phase
        // This start failed and a newer version is known: it is fetched and started by itself (no button to press).
        if (phase === "downloading" && s.update.after_failure) return t("Downloading v{version}; it installs and starts by itself when done", "正在下载新版本 v{version}，下载后会自动安装并重新启动", {version: s.update.candidate ? s.update.candidate.product_version || "" : ""})
        if (phase === "downloading" && s.update.background) return t("Downloading v{version} in the background", "正在后台下载 v{version}", {version: s.update.candidate ? s.update.candidate.product_version || "" : ""})
        if (phase === "downloading" && s.update.stage === "verifying") return t("Checking the update", "正在校验更新")
        if (phase === "downloading" && s.update.stage === "preparing") return t("Preparing to install", "正在准备安装")
        if (phase === "downloading" && s.update.stage === "again") return t("A file did not pass its check; downloading it again {percent}", "文件校验未通过，正在重新下载 {percent}", {percent: percent(s.update.progress)})
        if (phase === "downloading" && s.update.stage === "switching") return t("Switching download source {percent}", "正在切换下载源 {percent}", {percent: percent(s.update.progress)})
        if (phase === "downloading") return t("Downloading update {percent}", "正在下载更新 {percent}", {percent: percent(s.update.progress)})
        if (phase === "waiting" && s.update.waits_for === "download") return t("Stopping the model download, then updating", "正在停止模型下载，然后更新")
        if (phase === "waiting") return s.update.held ? t("Updates once you resume the queue and it finishes", "队列继续并完成后自动更新")
                                                       : t("Updating when the queue finishes", "队列全部完成后自动更新")
        if (phase === "restarting") return t("Restarting FreeVideo…", "正在重启 FreeVideo…")
        if (phase === "engine") return t("Updating…", "正在更新…")
        if (phase === "checking") return t("Checking for updates…", "正在检查更新…")
        if (s.update.status === "error") return t("Update incomplete", "更新未完成")
        if (s.update.candidate) return t("FreeVideo {version} is available", "FreeVideo {version} 可以更新", {version: releaseVersion(s.update.candidate)})
        return t("New engine {version} is ready", "新版引擎 {version} 已就绪", {version: releaseVersion(currentRelease)})
    }
    function updateExplanation() {
        var phase = s.update.phase
        if (phase === "downloading" && s.update.background) return ""   // installs at the next start; nothing restarts now
        if (phase === "downloading") return t("FreeVideo restarts when the download finishes. Models and settings are kept.", "下载完成后自动重启，模型和设置都会保留。")
        if (phase === "waiting" && s.update.waits_for === "download") return downloadStopText()
        if (phase === "waiting") return s.update.held ? heldUpdateText()
                                                       : t("Nothing in progress is interrupted. FreeVideo restarts on its own afterwards.", "正在生成的作品不会中断，完成后自动重启更新。")
        if (phase === "restarting" || phase === "engine") return t("FreeVideo restarts once; open pages refresh automatically.", "FreeVideo 会重启一次，已打开的页面会自动刷新。")
        if (phase === "checking") return ""
        if (s.update.status === "error" && s.update.after_failure && s.update.after_failure_reason)
            return t("The new version could not be downloaded either. {reason} Click \"Retry launch\" to try again.", "新版本也未能下载。{reason}请点“重试启动”再试。", {reason: s.update.after_failure_reason})
        if (s.update.status === "error" && s.update.after_failure) return t("The new version could not be downloaded either. Check the network, then click \"Retry launch\".", "新版本也未能下载，请检查网络后点“重试启动”。")
        if (s.update.status === "error" && s.update.error) return s.update.error
        if (s.update.candidate && s.update.manual) return t("Current version {version}. Download it and replace this version; models and settings are kept.",
            "当前版本 {version}。下载新版后替换当前版本，模型和设置会保留。", {version: releaseVersion(currentRelease)})
        if (s.update.candidate) return t("Current version {version}. Updating keeps your models and settings and takes about a minute.",
            "当前版本 {version}。更新会保留模型和设置，约需 1 分钟。", {version: releaseVersion(currentRelease)})
        // Not read: it is not spoken of, no dash in its place.
        if (engineVersion === "—") return t("Updating takes about a minute and keeps your models and settings.", "更新约需 1 分钟，模型和设置都会保留。")
        return t("Installed engine {version}. Updating takes about a minute and keeps your models and settings.", "已安装引擎 {version}。更新约需 1 分钟，模型和设置都会保留。",
                 {version: engineVersion})
    }
    // A narrow window may wrap the waiting sentence; "自动继续" is not split in the middle.
    function keepTogether(text) { return String(text).replace("自动继续", "自\u2060动\u2060继\u2060续") }
    // A fault from before (the browser did not open, a click that failed) is no fault of this plan: the key stays lit under its
    // card. A plan's own faults make it "Check again". Without the agreement the key still takes a click: it leads to the box that has to be ticked.
    readonly property bool consentMissing: !accepted && !s.busy && !s.setup_pending
        && (s.page === "launcher" && !!s.needs_consent || s.page === "progress" && s.status === "review" && !s.retry_kind)
    function showConsent() {
        var box = s.page === "launcher" ? launchConsent : installConsent
        bringIntoView(box, scroll)
        box.forceActiveFocus(Qt.TabFocusReason)     // with its focus ring
    }
    // Once the page is laid out with the line in it.
    Timer {
        id: bringSoon; interval: 60
        onTriggered: {
            [runtimeImportNotice, offlineImportNotice, runtimeImportLine, offlineImportLine].forEach(function(line) { bringIntoView(line, scroll) });
            [modelsImportNotice, modelsImportFailure, modelsImportLine].forEach(function(line) { bringIntoView(line, modelsScroll) })
        }
    }
    function bringIntoView(item, pane) {
        if (!item.visible) return
        var view = pane.contentItem, y = item.mapToItem(view.contentItem, 0, 0).y
        if (y < view.contentY || y + item.height > view.contentY + view.height)
            view.contentY = Math.max(0, Math.min(y - 24, view.contentHeight - view.height))
    }
    // Why the key that goes on is grey, beside it. A folder's fault stands under its field, a running operation in its own line.
    // What an offline package box answers to what was dropped on it: under the box.
    readonly property string importNotice: ["not_a_package", "drop_local_zip", "import_queued"].indexOf(s.action_notice_key) >= 0 ? s.action_notice : ""
    readonly property string primaryReason: s.busy || s.setup_pending ? "" : needsRuntime ? t("Choose the environment package first.", "请先选择环境包。")
        : consentMissing ? t("Tick the agreement first.", "请先勾选同意。") : ""
    // The same for the Models page: what is running, or what "Check & continue" still needs there.
    readonly property bool modelKeyHeld: modelRows.some(function(m) { return (m.state === "missing" || m.state === "paused") && m.can_act === false })
    function primaryText() {
        if (s.retry_kind) return retryText()
        if (s.offline.status === "review") return t("Confirm & continue", "确认并继续")
        if (needsRuntime) return t("Next", "下一步")
        // Automatic install sets up the environment and opens FreeVideo; Offline install goes on to its import page.
        if (s.page === "comfy" && s.environment_alone) return t("Install", "安装")  // the environment package alone: no model step
        if (s.page === "comfy" && s.first_start) return firstPickOffline || s.form.model_dirs.length > 0 ? t("Next", "下一步") : s.install_continues ? t("Continue install", "继续安装") : t("Install", "安装")
        if (s.page === "comfy") return t("Continue", "继续")
        if (needsPackages) return t("Choose offline packages", "选择离线包")
        if (s.page === "models") return usingRuntime && !offlineSelected ? t("Download models & continue", "下载模型并继续") : t("Check & continue", "检查并继续")
        if (updateFirst) return t("Update & launch", "更新并启动")
        if (s.page === "launcher") return s.status === "open" ? t("Open FreeVideo", "打开 FreeVideo") : s.status === "restart-required" ? t("Connect again", "重新连接") : t("Launch FreeVideo", "启动 FreeVideo")
        return s.status === "review" ? t("Install & launch", "安装并启动") : s.status === "restart-required" ? t("Connect again", "重新连接") : t("Check & resume", "检查并继续")
    }
    // A switch asked for by opening the file: the report is offered when the second try failed as well.
    readonly property bool firstSwitchFailure: !!s.switch_failed && !s.switch_failed.again
    // Its card names the switch, so the cause goes under it: in the words a known one has, nothing for one nobody knows
    // (the technical details keep the original line).
    function switchCause() {
        // A download that broke off is said with the version it was for.
        if (s.failure.kind !== "unknown" && !(s.failure.kind === "download" && s.switch_failed.network)) return [s.failure.title || "", s.failure.detail || s.failure.action || ""].join("\n")
        return s.switch_failed.network ? t("{version} did not finish downloading. Check the network, then try again.", "{version} 没有下载完，请检查网络后重试。", {version: s.switch_failed.new}) : ""
    }
    readonly property string failureText: withoutInvitation(s.switch_failed ? switchCause() : String(s.failure.detail || s.failure.action || ""))
    readonly property bool reportInvited: !firstSwitchFailure && !diskFailure && !notAFault && !driverCard && s.failure.kind !== "model-folder-crowded"
    // The card says what the report is for in its own line over the keys: the same sentence at the end of the advice is left out.
    function withoutInvitation(text) {
        var ask = t("Send us the report and we'll tune FreeVideo for your device.", "把报告发给我们，我们会针对你的设备专门优化。")
        if (!reportInvited) return text
        return text.split("\n").map(function(line) {
            var said = line.trim(), rest = said.slice(0, -ask.length).trim()
            return said.slice(-ask.length) === ask && (!rest || /[.!?。！？]$/.test(rest)) ? rest : line
        }).join("\n")
    }
    function retryText() {
        // A cause that names the button by its usual name keeps that name.
        if (s.switch_failed && failureText.indexOf(t("Retry installation", "重试安装")) < 0) return t("Retry", "重试")
        if (s.retry_kind === "check") return t("Check again", "重新检查")
        // The stop note names this button.
        if (s.retry_kind === "install" && setupStopped) return t("Check & resume", "检查并继续")
        if (s.retry_kind === "install" && setupInterrupted) return t("Continue install", "继续安装")
        // A step that failed is run again from that step; the finished steps are kept. A text that asks for the key by its
        // usual name finds it under that name.
        if (s.retry_kind === "install" && !!s.failure.step && failureText.indexOf(t("Retry installation", "重试安装")) < 0) return t("Retry failed step", "重试失败步骤")
        // The failure text names the button that rechecks, so the button carries the same name.
        if (s.retry_kind === "launch" && s.failure.kind === "disk") return t("Check again", "重新检查")
        if (s.retry_kind === "launch" && s.failure.kind === "comfy-restart") return t("Connect again", "重新连接")
        if (s.retry_kind === "launch") return t("Retry launch", "重试启动")
        if (s.retry_kind === "prepare" && usingRuntime && !offlineSelected) return t("Retry download", "重试下载")
        if (s.retry_kind === "import" || s.retry_kind === "prepare") return t("Retry import", "重试导入")
        return t("Retry installation", "重试安装")
    }
    // The video model's installation waited for another download: its plan is on the Installation page once it is its turn.
    property bool videoWaited: false
    onSChanged: {
        if (videoWaited && s.page === "progress" && pane === "models") pane = "page"
        videoWaited = (s.model_list || []).some(function(m) { return m.waiting === true })
        if (s.page !== previousPage) {
            Qt.callLater(function() { scroll.contentItem.contentY = 0 })
            if (previousPage) pageEnter.restart()
        }
        previousPage = s.page
        // A setup that waits for a video keeps the user's consent; leaving the wait asks again.
        if (s.status !== previousStatus || s.review_id !== previousReview) accepted = !!s.setup_job_wait
        else if (previousJobWait && !s.setup_job_wait) accepted = false
        previousJobWait = !!s.setup_job_wait
        previousStatus = s.status; previousReview = s.review_id
        // Open details stay open while the same card is showing: the text can gain a line between two refreshes.
        var failure = s.failure || {}
        var failureKey = s.error ? (failure.kind || "") + "|" + (failure.title || "") : ""
        if (s.error !== previousError) {
            if (failureKey !== previousFailureKey) errorDetailsOpen = false
            if (s.error && failureKey !== previousFailureKey) Qt.callLater(function() { scroll.contentItem.contentY = 0 })
        }
        previousError = s.error; previousFailureKey = failureKey
    }
    // A new page settles in rather than snapping.
    ParallelAnimation {
        id: pageEnter
        NumberAnimation { target: page; property: "opacity"; from: 0; to: 1; duration: 220; easing.type: Easing.OutCubic }
        NumberAnimation { target: pageShift; property: "y"; from: 8; to: 0; duration: 260; easing.type: Easing.OutCubic }
    }
    function askStop(again) {
        var choice = backend.stopChoice()
        if (choice.kind === "idle" || again && choice.kind === "queued") backend.action(again ? "restart-engine" : "stop-engine", false)      // a restart keeps what waits
        else if (choice.kind) stopAsk = {kind: choice.kind, count: choice.count, videos: choice.videos ? choice.videos.kind : "", again: !!again}
    }
    function restartQuestion(ask) {
        if (ask.kind === "unfinished") {        // pictures are not kept, and of the videos what would be said without them
            var pictures = t("Unfinished images are not kept.", "没有做完的图片不会保留。")
            return ask.videos === "generating" || ask.videos === "both"
                ? restartQuestion({kind: ask.videos}) + (uiLanguage.indexOf("zh") === 0 ? "" : " ") + pictures : pictures
        }
        if (ask.kind === "both") return t("The video being generated will start over. Queued videos are kept.", "正在生成的视频会重新开始，排队的保留。")
        if (ask.kind === "unknown")
            return t("If a video is being generated, it will start over. Queued videos are kept.", "如有视频正在生成，会重新开始；排队的保留。")
        return t("The video being generated will start over.", "正在生成的视频会重新开始。")
    }
    function stopQuestion(ask) {
        if (!ask) return ""
        if (ask.again) return restartQuestion(ask)
        var values = {count: ask.count}
        if (ask.kind === "unfinished")
            return ask.count === 1 ? t("1 creation is not finished. Stopping FreeVideo discards it.", "还有 {count} 个作品没有做完，停止 FreeVideo 后不会保留。", values)
                                   : t("{count} creations are not finished. Stopping FreeVideo discards them.", "还有 {count} 个作品没有做完，停止 FreeVideo 后不会保留。", values)
        if (ask.kind === "queued")
            return ask.count === 1 ? t("1 video is waiting in the queue. Stopping FreeVideo removes it from the queue.", "队列中有 {count} 个视频在等待。停止 FreeVideo 后，它们会从队列中移除。", values)
                                   : t("{count} videos are waiting in the queue. Stopping FreeVideo removes them from the queue.", "队列中有 {count} 个视频在等待。停止 FreeVideo 后，它们会从队列中移除。", values)
        if (ask.kind === "both")
            return ask.count === 1 ? t("A video is being generated and 1 more is waiting. Stopping FreeVideo interrupts the generation and removes the waiting one from the queue.", "正在生成视频，另有 {count} 个在排队。停止 FreeVideo 会中断这次生成，排队的视频也会移除。", values)
                                   : t("A video is being generated and {count} more are waiting. Stopping FreeVideo interrupts the generation and removes the waiting ones from the queue.", "正在生成视频，另有 {count} 个在排队。停止 FreeVideo 会中断这次生成，排队的视频也会移除。", values)
        if (ask.kind === "unknown")
            return t("FreeVideo could not check whether a video is being generated. Stopping interrupts any generation in progress.", "未能确认是否有视频正在生成。停止会中断可能正在进行的生成。")
        return t("A video is being generated. Stopping FreeVideo interrupts it.", "正在生成视频。停止 FreeVideo 会中断这次生成。")
    }
    function pausedCloseQuestion(count, place) {
        var values = {count: count}
        if (place === "menubar")
            return count === 1 ? t("The queue is paused and 1 video is waiting. Exit stops FreeVideo and removes it from the queue. Running in the background keeps it, and the queue stays paused. You can reopen this window from the menu bar icon.", "队列已暂停，有 {count} 个视频在等待。退出会停止 FreeVideo，这些视频会从队列中移除；在后台运行时，它们会保留，队列仍然暂停。可以从菜单栏图标重新打开这个窗口。", values)
                               : t("The queue is paused and {count} videos are waiting. Exit stops FreeVideo and removes them from the queue. Running in the background keeps them, and the queue stays paused. You can reopen this window from the menu bar icon.", "队列已暂停，有 {count} 个视频在等待。退出会停止 FreeVideo，这些视频会从队列中移除；在后台运行时，它们会保留，队列仍然暂停。可以从菜单栏图标重新打开这个窗口。", values)
        if (place === "taskbar")
            return count === 1 ? t("The queue is paused and 1 video is waiting. Exit stops FreeVideo and removes it from the queue. Running in the background keeps it, and the queue stays paused. You can reopen this window from the taskbar.", "队列已暂停，有 {count} 个视频在等待。退出会停止 FreeVideo，这些视频会从队列中移除；在后台运行时，它们会保留，队列仍然暂停。可以从任务栏重新打开这个窗口。", values)
                               : t("The queue is paused and {count} videos are waiting. Exit stops FreeVideo and removes them from the queue. Running in the background keeps them, and the queue stays paused. You can reopen this window from the taskbar.", "队列已暂停，有 {count} 个视频在等待。退出会停止 FreeVideo，这些视频会从队列中移除；在后台运行时，它们会保留，队列仍然暂停。可以从任务栏重新打开这个窗口。", values)
        return count === 1 ? t("The queue is paused and 1 video is waiting. Exit stops FreeVideo and removes it from the queue. Running in the background keeps it, and the queue stays paused. You can reopen this window from the tray icon.", "队列已暂停，有 {count} 个视频在等待。退出会停止 FreeVideo，这些视频会从队列中移除；在后台运行时，它们会保留，队列仍然暂停。可以从托盘图标重新打开这个窗口。", values)
                           : t("The queue is paused and {count} videos are waiting. Exit stops FreeVideo and removes them from the queue. Running in the background keeps them, and the queue stays paused. You can reopen this window from the tray icon.", "队列已暂停，有 {count} 个视频在等待。退出会停止 FreeVideo，这些视频会从队列中移除；在后台运行时，它们会保留，队列仍然暂停。可以从托盘图标重新打开这个窗口。", values)
    }
    function unfinishedCloseQuestion(count) {
        var values = {count: count}
        return count === 1 ? t("1 creation is not finished. Exiting discards it; in the background it continues.", "还有 {count} 个作品没有做完，退出后不会保留；后台运行时会继续生成。", values)
                           : t("{count} creations are not finished. Exiting discards them; in the background they continue.", "还有 {count} 个作品没有做完，退出后不会保留；后台运行时会继续生成。", values)
    }
    function askClose() {
        var choice = backend.closeChoice()
        if (choice) { closePlace = backend.returnPlace(); closeWaiting = backend.closeWaiting(); closeDownloading = backend.closeDownloading(); closeChoice = choice }
        else backend.close()
    }
    // The tray's Exit: only something being generated, a video that may be, or ones waiting in a paused queue still get the
    // choice, so none is stopped or dropped unasked.
    function exitAfterQuestions() {
        askBeforeExit()
        if (closeChoice === "") backend.close()
    }
    function askBeforeExit() {
        var choice = backend.closeChoice()
        if (choice === "generating" || choice === "unknown" || choice === "paused" || choice === "unfinished") { closePlace = backend.returnPlace(); closeWaiting = backend.closeWaiting(); closeDownloading = backend.closeDownloading(); closeChoice = choice }
    }
    function askExit() {
        if (s.busy && !s.cleanup.busy) closePending = true
        else exitAfterQuestions()
    }
    // The system ends the program (Cmd-Q on a Mac): the same questions, and with nothing to ask the end itself is left to it.
    function askQuit() {
        if (closePending || closeChoice !== "") return
        if (s.busy && !s.cleanup.busy) closePending = true
        else askBeforeExit()
    }
    onClosing: function(event) {
        event.accepted = false
        if (s.busy && !s.cleanup.busy) closePending = true
        else askClose()
    }

    Rectangle {
        id: sidebar
        objectName: "sidebar"
        width: win.narrow ? 64 : win.compact ? 200 : 232
        anchors.top: parent.top; anchors.bottom: parent.bottom; anchors.left: parent.left
        color: s.first_start || low ? theme.side : win.color
        Rectangle { width: 1; color: theme.border; anchors.right: parent.right; height: parent.height }
        ColumnLayout {
            anchors.fill: parent; anchors.margins: win.narrow ? 8 : 16; spacing: 4
            // The FreeVideo wordmark, as in the creative workspace header.
            Image {
                objectName: "brandWordmark"
                source: theme.lite ? "../assets/wordmark-light.svg" : "../assets/wordmark.png"; fillMode: Image.PreserveAspectFit
                visible: !win.narrow
                Layout.preferredWidth: 150; Layout.preferredHeight: 25
                Layout.topMargin: 14; Layout.leftMargin: 12; Layout.bottomMargin: 31
                smooth: true; mipmap: true
                Accessible.role: Accessible.Graphic; Accessible.name: "FreeVideo"
            }
            FNav { objectName: "navLauncher"; glyph: "play"; text: t("Launch", "启动"); iconOnly: win.narrow; Layout.fillWidth: true; selected: pane === "page" && s.page === "launcher"; enabled: s.selected && !s.busy; onClicked: { pane = "page"; backend.action("launcher", false) } }
            FNav { objectName: "navSetup"; glyph: "download"; text: t("Installation", "安装"); iconOnly: win.narrow; Layout.fillWidth: true; selected: pane === "page" && s.page !== "launcher"; enabled: (s.can_manage || s.first_use_installing || s.first_use_failed) && !s.portable; onClicked: { pane = "page"; backend.action("setup", false) } }
            FNav { objectName: "navModels"; glyph: "cube"; text: t("Models", "模型"); iconOnly: win.narrow; Layout.fillWidth: true; selected: pane === "models"; enabled: s.selected; onClicked: pane = "models" }
            FNav { objectName: "navAccel"; glyph: "bolt"; text: t("Speed", "加速"); iconOnly: win.narrow; Layout.fillWidth: true; selected: pane === "accel"; enabled: s.selected; visible: backend.accelShown; onClicked: pane = "accel" }
            FNav { objectName: "navTerminal"; glyph: "terminal"; text: t("Terminal", "终端"); iconOnly: win.narrow; Layout.fillWidth: true; selected: pane === "terminal"; onClicked: pane = "terminal" }
            FNav { objectName: "settingsButton"; glyph: "settings"; text: t("Settings", "设置"); iconOnly: win.narrow; Layout.fillWidth: true; selected: pane === "settings"; onClicked: pane = "settings" }
            Item { Layout.fillHeight: true }
            Rectangle {
                Layout.fillWidth: true; Layout.bottomMargin: 8; implicitHeight: busyBody.implicitHeight + 28
                radius: theme.radiusMd; color: theme.surface; border.color: theme.border
                // Waiting for the person to confirm the plan is not work in progress; the install page shows its own progress.
                opacity: s.working && s.page === "launcher" ? 1 : 0; visible: !win.narrow && opacity > 0
                Behavior on opacity { NumberAnimation { duration: 240; easing.type: Easing.OutCubic } }
                ColumnLayout {
                    id: busyBody; x: 14; y: 14; width: parent.width - 28; spacing: 8
                    RowLayout {
                        Layout.fillWidth: true
                        FText { text: t("Working", "正在处理"); font.pixelSize: theme.micro; font.weight: Font.DemiBold; Layout.fillWidth: true }
                        FText { text: s.elapsed; font.pixelSize: theme.micro; color: theme.muted }
                    }
                    FMeter { Layout.fillWidth: true; fraction: win.fraction(s.overall); active: true; subdued: true }
                    // Two lines at most, so a whole sentence (the check's) is read, not cut off; a longer step name still ends in "…".
                    // What an installation waits for is said whole: its second half is what the person wants to know.
                    FText { objectName: "busyNote"; text: win.checkingNewModel ? t("FreeVideo starts automatically when the check is done.", "检查完成后自动启动 FreeVideo。") : s.overall.label || (s.stopping ? t("Stopping…", "正在停止…") : t("Preparing…", "正在准备…")); font.pixelSize: theme.micro; color: theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: s.waits_for_video ? 6 : 2; elide: Text.ElideRight }
                }
            }
            FButton {
                id: versionInfoButton; objectName: "versionInfoButton"
                visible: !win.narrow
                text: (separateVersions ? t("Launcher ", "启动器 ") : "") + releaseVersion(currentRelease)
                flat: true; font.pixelSize: 11; Layout.topMargin: 12; leftPadding: 12
                Accessible.name: t("Version & release notes", "版本与更新说明")
                onClicked: releaseNotesOpen = true
                contentItem: ColumnLayout {
                    spacing: 2
                    Text { objectName: "launcherVersionLabel"; text: versionInfoButton.text; font: versionInfoButton.font
                           color: versionInfoButton.hovered ? theme.text : theme.accent; horizontalAlignment: Text.AlignLeft; Layout.fillWidth: true }
                    Text { objectName: "engineVersionLabel"; visible: separateVersions; text: t("Engine {version}", "引擎 {version}", {version: engineVersion})
                           font.family: backend.fontFamily; font.pixelSize: 10; color: theme.muted; horizontalAlignment: Text.AlignLeft; Layout.fillWidth: true }
                }
            }
        }
    }

    Rectangle {
        id: content
        anchors.left: sidebar.right; anchors.right: parent.right; anchors.top: parent.top; anchors.bottom: parent.bottom
        color: theme.canvas
        // First-install backlight: a blue wash from above and a brighter pool along the bottom edge.
        component Glow: Shape {
            property real cx; property real cy; property real r; property color c; property real a
            anchors.fill: parent; preferredRendererType: Shape.CurveRenderer
            ShapePath { strokeWidth: -1; strokeColor: "transparent"
                fillGradient: RadialGradient { centerX: cx; centerY: cy; centerRadius: r; focalX: cx; focalY: cy
                    GradientStop { position: 0; color: Qt.alpha(c, a) }
                    GradientStop { position: 0.22; color: Qt.alpha(c, a * 0.72) }
                    GradientStop { position: 0.48; color: Qt.alpha(c, a * 0.34) }
                    GradientStop { position: 0.75; color: Qt.alpha(c, a * 0.10) }
                    GradientStop { position: 1; color: Qt.alpha(c, 0) } }
                PathRectangle { x: 0; y: 0; width: content.width; height: content.height } }
        }
        Item {
            objectName: "installBacklight"; anchors.fill: parent; visible: s.first_start || !!low
            Glow { cx: content.width * 0.5; cy: -content.height * 0.30; r: content.width * 0.95; c: "#1b94fc"; a: theme.lite ? 0.08 : 0.16 }
        }
        Item {
            objectName: "pageBacklight"; anchors.fill: parent; visible: !s.first_start && !low
            // One faint light at the top of the page, in the accent; nothing else on the canvas.
            Glow { cx: content.width * 0.5; cy: -content.height * 0.35; r: content.width * 0.8; c: theme.accent; a: theme.lite ? 0.04 : 0.07 }
        }
        Item {
            id: header; height: shortWindow ? 52 : 64; anchors.top: parent.top; width: parent.width
            // The setup guide sits over the centre of the page column; on a
            // narrow window it gives way to the controls on the right.
            Row {
                id: steps
                objectName: "setupSteps"
                visible: win.pane === "page" && s.page !== "launcher" && !s.first_start && !low
                spacing: win.narrow ? 4 : win.compact ? 8 : 12
                anchors.verticalCenter: parent.verticalCenter
                x: win.narrow ? 12 : Math.max(20, Math.min((parent.width - width) / 2, headerTools.x - width - 16))
                Repeater {
                    model: win.stepNames
                    delegate: Row {
                        required property string modelData; required property int index
                        spacing: win.narrow ? 4 : win.compact ? 8 : 12
                        Item {
                            visible: index > 0; width: win.narrow ? 8 : win.compact ? 14 : 32; height: 2; anchors.verticalCenter: parent.verticalCenter
                            Rectangle { anchors.verticalCenter: parent.verticalCenter; width: parent.width; height: 1; color: theme.border }
                            Rectangle {
                                anchors.verticalCenter: parent.verticalCenter; height: 1; color: theme.accentDim
                                width: index <= win.step ? parent.width : 0
                                Behavior on width { NumberAnimation { duration: 420; easing.type: Easing.OutCubic } }
                            }
                        }
                        Row {
                            spacing: win.narrow ? 4 : 8; anchors.verticalCenter: parent.verticalCenter
                            Rectangle {
                                width: 20; height: 20; radius: 10; anchors.verticalCenter: parent.verticalCenter
                                color: index < win.step ? theme.accentSubtle : index === win.step ? theme.accent : "transparent"
                                border.width: index > win.step ? 1 : 0; border.color: theme.sheen
                                scale: index === win.step ? 1 : 0.9
                                Behavior on color { ColorAnimation { duration: 220 } }
                                Behavior on scale { NumberAnimation { duration: 320; easing.type: Easing.OutBack } }
                                FText { anchors.centerIn: parent; text: index < win.step ? "✓" : String(index + 1); font.pixelSize: 11; font.weight: Font.DemiBold
                                        color: index === win.step ? theme.bg : index < win.step ? theme.accent : theme.muted }
                            }
                            FText { visible: !win.narrow || index === win.step; anchors.verticalCenter: parent.verticalCenter; text: modelData; font.pixelSize: theme.micro + 1
                                    font.weight: index === win.step ? Font.DemiBold : Font.Normal; color: index === win.step ? theme.text : theme.muted }
                        }
                    }
                }
            }
            Row {
                id: headerTools
                anchors.right: parent.right; anchors.rightMargin: win.narrow ? 12 : 20; anchors.verticalCenter: parent.verticalCenter
                spacing: 12
                // The same height as the language key, with its top and bottom edges; fully round, since it only shows a state.
                // The dot and the word are centred as one by their ink (measured as in the language key).
                Rectangle {
                    id: pill; objectName: "connectedPill"
                    // Only on the home page (12-18, A9 #4): on the install, progress and failure pages the local
                    // service running says nothing to the user, and it reads as the network being fine.
                    visible: s.status === "open" && s.page === "launcher"; anchors.verticalCenter: parent.verticalCenter
                    readonly property real dpr: Screen.devicePixelRatio || 1
                    readonly property real px: theme.micro
                    readonly property int dotSize: 7
                    readonly property int gap: 6
                    readonly property int pad: 12
                    TextMetrics { id: connectedInk; font.hintingPreference: Font.PreferNoHinting; font.pixelSize: pill.px * 16; text: connected.text }
                    readonly property real inkLeft: connectedInk.tightBoundingRect.x / 16
                    readonly property real inkRight: (connectedInk.tightBoundingRect.x + connectedInk.tightBoundingRect.width) / 16
                    TextMetrics { id: connectedFirst; font.hintingPreference: Font.PreferNoHinting; font.pixelSize: pill.px * 16; text: connected.text.charAt(0) }
                    readonly property real inkMiddle: (connectedFirst.tightBoundingRect.y + connectedFirst.tightBoundingRect.height / 2) / 16
                    readonly property real inkWidth: dotSize + gap + inkRight - inkLeft
                    readonly property real start: Math.round((width - inkWidth) / 2 * dpr) / dpr
                    readonly property real baselineY: Math.round((height / 2 - inkMiddle) * dpr) / dpr
                    height: theme.heightSm; radius: height / 2; color: theme.successSubtle
                    width: Math.ceil((inkWidth + 2 * pad) * dpr) / dpr
                    Rectangle {
                        id: liveDot; objectName: "connectedDot"
                        x: pill.start; y: (pill.height - pill.dotSize) / 2
                        width: pill.dotSize; height: pill.dotSize; radius: pill.dotSize / 2; color: theme.success
                        SequentialAnimation on opacity {
                            running: liveDot.visible; loops: Animation.Infinite
                            NumberAnimation { to: 0.35; duration: 1400; easing.type: Easing.InOutSine }
                            NumberAnimation { to: 1; duration: 1400; easing.type: Easing.InOutSine }
                        }
                    }
                    FText {
                        id: connected; objectName: "connectedText"; wrapMode: Text.NoWrap
                        x: pill.start + pill.dotSize + pill.gap - pill.inkLeft; y: pill.baselineY - baselineOffset
                        text: t("Connected", "已连接"); font.pixelSize: pill.px; font.hintingPreference: Font.PreferNoHinting; color: theme.success
                    }
                }
                // The interface language: a globe and the shown language's own name; the list follows the system or names one.
                FLanguage {
                    objectName: "languageSwitch"; anchors.verticalCenter: parent.verticalCenter
                    languages: s.languages || []; setting: s.language_setting || "auto"; shown: win.uiLanguage; system: s.system_language || win.uiLanguage
                    t: win.t
                    onPicked: function(value) { backend.edit("language", value) }
                }
            }
        }
        ScrollView {
            ScrollBar.vertical: FScrollBar {}
            ScrollBar.horizontal: FScrollBar { policy: ScrollBar.AlwaysOff }
            id: scroll; objectName: "pageScroll"
            anchors.top: header.bottom; anchors.bottom: footer.top; width: parent.width; visible: win.pane === "page"
            clip: true; contentWidth: availableWidth
            ColumnLayout {
                id: page
                width: Math.min(scroll.availableWidth - (win.narrow ? 24 : win.compact ? 36 : 64), 820)
                x: (scroll.availableWidth-width)/2
                spacing: shortWindow ? 14 : 20
                transform: Translate { id: pageShift }
                Item { Layout.preferredHeight: s.first_start || low ? (shortWindow ? 84 : Math.max(84, Math.round(scroll.height * 0.22))) : (shortWindow ? 0 : 16) }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 8; Layout.bottomMargin: shortWindow ? 0 : 10
                    FText { objectName: "pageHeading"; horizontalAlignment: Text.AlignHCenter; text: s.page === "progress" && s.switch_failed ? t("Switch to FreeVideo {new}", "切换到 FreeVideo {new}", s.switch_failed) : s.page === "launcher" ? t("Launch", "启动") : low ? (lowMemory ? t("Not enough graphics memory", "显存不足") : t("Graphics card not supported", "显卡不受支持")) : s.disk_away ? t("The disk is not connected", "这块硬盘没有连接") : s.page === "comfy" ? t("Set up FreeVideo", "安装 FreeVideo") : s.page === "models" ? t("Set up your models", "准备模型") : s.status === "review" ? t("Ready to install", "确认安装") : s.busy ? t("Setting things up", "正在准备 FreeVideo") : (s.failure && (s.failure.kind === "permission" || s.failure.kind === "folder-denied" || s.failure.kind === "engine-folder-denied")) ? t("Set up FreeVideo", "安装 FreeVideo") : t("Continue your setup", "继续安装"); font.pixelSize: win.compact ? 26 : theme.hero; font.weight: Font.DemiBold; font.letterSpacing: -0.6; Layout.fillWidth: true }
                    FText { objectName: "actionNotice"; visible: !!s.action_notice && !(importNotice && (runtimeImportCard.visible || offlineImportCard.visible)); text: s.action_notice || ""; color: theme.muted; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter }
                    RowLayout {
                        objectName: "mainPageAddress"; visible: s.action_notice_key === "update_page_failed" && !!(s.update && s.update.release_page); Layout.fillWidth: true; spacing: 8
                        FText { text: (s.update && s.update.release_page) || ""; color: theme.text; elide: Text.ElideMiddle; Layout.fillWidth: true }
                        FButton { text: t("Copy address", "复制地址"); flat: true; implicitHeight: theme.heightSm; onClicked: backend.copy(s.update.release_page) }
                    }
                }

                // Not for the task this page already shows, with its own progress and Pause: installing, or starting FreeVideo. Nor on the
                // launch page for an update being fetched: its card says so, and FreeVideo can be launched meanwhile.
                FText { objectName: "operationBusyReason"; visible: !s.can_manage && !s.action_notice && !(s.busy && !s.cleanup.busy && (s.page === "progress" || s.page === "launcher")) && !(s.page === "launcher" && s.only_updating); text: s.busy_reason; color: theme.muted; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter }

                Rectangle {
                    id: failureCard
                    objectName: "failureCard"; visible: !!s.error && !low; Layout.fillWidth: true
                    // As far from the next card as that page's cards are from each other.
                    Layout.bottomMargin: s.page === "launcher" || s.page === "models" ? 16 - page.spacing : 0
                    implicitHeight: failureBody.implicitHeight + 36; radius: theme.radiusMd
                    // A stopped installation is no error: the neutral card, not the red one.
                    color: setupStopped || setupInterrupted ? theme.surface : theme.dangerSubtle; border.color: setupStopped || setupInterrupted ? theme.border : theme.dangerLine
                    // A new problem settles in above the page, like other state cards.
                    transform: Translate { id: failureShift }
                    onVisibleChanged: if (visible) failureIn.restart()
                    ParallelAnimation {
                        id: failureIn
                        NumberAnimation { target: failureCard; property: "opacity"; from: 0; to: 1; duration: 220; easing.type: Easing.OutCubic }
                        NumberAnimation { target: failureShift; property: "y"; from: -6; to: 0; duration: 300; easing.type: Easing.OutCubic }
                    }
                    ColumnLayout {
                        id: failureBody; x: 22; y: 18; width: parent.width - 44;      // its sides as those of the cards below; no taller, for the keys in a short window
                        spacing: 10
                        FText { objectName: "failureTitle"; text: s.switch_failed ? t("FreeVideo did not switch to {new}. {old} is still in use.", "没有切换到 {new}，现在仍是 {old}。", s.switch_failed) : s.failure.kind === "version-incomplete" ? versionIncompleteTitle() : (holdNames(s.failure.title) || t("Couldn’t complete this step", "暂时未能完成")); color: setupStopped || setupInterrupted ? theme.text : theme.danger; font.weight: Font.DemiBold; Layout.fillWidth: true }
                        // One paragraph per line, 8 px apart, so what happened, what to do and what it costs read apart.
                        ColumnLayout {
                            objectName: "failureParagraphs"; visible: failureText.trim().length > 0; Layout.fillWidth: true; spacing: 8
                            Repeater {
                                model: failureText.split("\n").filter(line => line.trim().length > 0)
                                FText { text: holdNames(modelData); color: theme.text; Layout.fillWidth: true }
                            }
                        }
                        FText { visible: !!s.failure.note; text: holdNames(s.failure.note); color: theme.muted; Layout.fillWidth: true }
                        // What each download source returned: one short line per source.
                        FText { objectName: "failureSources"; visible: errorDetailsOpen && !!s.failure.sources; text: sourceLines(s.failure.sources); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        TextEdit {
                            objectName: "failurePath"; visible: !!s.failure.path; text: s.failure.path || ""; font.family: backend.fontFamily
                            readOnly: true; selectByMouse: true; wrapMode: Text.WrapAnywhere; textFormat: TextEdit.PlainText
                            color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                            selectionColor: theme.accentDim; selectedTextColor: theme.text
                        }
                        // Repair sets up again from the launcher's own engine, so it brings the update along.
                        FText { objectName: "repairUpdatesEngine"; visible: !!s.update.with_repair; Layout.fillWidth: true; color: theme.text
                                text: t("Repair also updates the engine to {version}.", "修复时会一并更新到新版引擎 {version}。", {version: releaseVersion(currentRelease)}) }
                        // The other version's files are gone: every version is on the release page.
                        FButton { objectName: "versionIncompleteDownload"; visible: s.failure.kind === "version-incomplete"; flat: true; flushLeft: true
                                  Layout.maximumWidth: failureBody.width  // a long translation wraps inside the card, from the left
                                  text: t("Download from the release page ↗", "去发布页手动下载 ↗"); onClicked: backend.link("https://github.com/FlashML-org/FreeVideo/releases") }
                        // The bundled Git did not start: the offline packages install without Git (README, Windows). Its own line under
                        // the advice, above the buttons.
                        FButton { objectName: "offlinePackagesLink"; visible: s.failure.kind === "bundled-git-start" && !!s.offline.runtime_supported; link: true; flat: true; flushLeft: true; Layout.maximumWidth: parent.width
                                  text: t("Or use the offline packages, no Git needed ↗", "也可以改用离线安装包，不需要 Git ↗"); onClicked: backend.link("https://github.com/FlashML-org/FreeVideo" + (win.uiLanguage.indexOf("zh") === 0 ? "/blob/main/README.zh-CN.md" : "") + "#windows") }
                        // Nothing could be downloaded: the packages brought from another place install without a connection.
                        FButton { objectName: "offlineWay"; visible: !!s.offline_way && s.retry_kind === "install" && (s.failure.kind === "download" || s.failure.kind === "setup-tool-download"); enabled: !s.busy
                                  link: true; flat: true; flushLeft: true; Layout.maximumWidth: parent.width
                                  text: t("Or install from an offline package", "也可以用离线包安装"); onClicked: backend.action("offline-packages", false) }
                        // Every failure that offers a report says what the report is for, in the words the web pages use.
                        FText { objectName: "failureReportInvite"; visible: reportInvited; Layout.fillWidth: true
                                color: theme.muted; font.pixelSize: theme.micro
                                text: t("Send us the report and we'll tune FreeVideo for your device.", "把报告发给我们，我们会针对你的设备专门优化。") }
                        Flow {
                            // No row (and no space for one) when the card has no button to show.
                            objectName: "failureActions"; visible: !notAFault && !crowdedFolderNoButtons; Layout.fillWidth: true; spacing: 8
                            // Actions that resolve the problem first, then the report buttons.
                            FButton { objectName: "copyUnopened"; visible: !!s.unopened; text: t("Copy address", "复制地址"); onClicked: backend.copy(s.unopened) }
                            // The version still in use, without looking for its icon.
                            FButton { objectName: "openKeptVersion"; visible: !!s.switch_failed; enabled: !s.busy; text: s.switch_failed ? t("Open {old}", "打开 {old}", s.switch_failed) : ""
                                      onClicked: backend.action("open-kept", false) }
                            FButton { objectName: "moveToDisk"; visible: diskFailure && s.form.new_comfy && !!bestDisk; enabled: !s.busy; primary: true
                                      text: bestDisk ? t("Install on \"{name}\"", "改装到“{name}”", {name: bestDisk.name}) : ""
                                      onClicked: backend.useDisk(bestDisk.path) }
                            FButton { objectName: "chooseDisk"; visible: diskFailure && s.form.new_comfy && diskChoices.length > (bestDisk ? 1 : 0); enabled: !s.busy
                                      text: t("Other disks…", "其他硬盘…"); onClicked: diskDialogOpen = true }
                            FButton { objectName: "chooseOtherFolder"; visible: s.failure.kind === "disk-missing" && s.form.new_comfy && !diskChoices.length; enabled: s.can_manage
                                      text: t("Choose a folder…", "选择文件夹…"); onClicked: backend.browse("disk") }
                            FButton { objectName: "diskCleanupButton"; visible: s.failure.kind === "disk"; enabled: s.can_cleanup || filesShown; text: filesShown ? t("Clean up…", "清理…") : t("Clean download cache", "清理缓存"); onClicked: if (filesShown) showFiles(); else { settingsTab = "general"; settingsOpen = true; backend.cleanupDownloads(false) } }
                            FButton { objectName: "changeSource"; visible: s.failure.kind === "download" && s.failure.wrong_file !== "all" || s.failure.kind === "model-source"; text: t("Change source", "切换下载源"); onClicked: { settingsTab = "downloads"; settingsOpen = true } }
                            FButton { objectName: "changeAddress"; visible: s.failure.kind === "port-taken"; text: t("Change address", "更改地址"); onClicked: { settingsTab = "advanced"; settingsOpen = true } }
                            // A model folder that held too much to check: check again without it, or remove it under "Reuse models".
                            // Offline packages download nothing, so there the folder can only be removed (the main button).
                            FButton { objectName: "skipModelFolder"; visible: s.failure.kind === "model-folder-crowded" && !s.failure.offline; primary: true; enabled: !s.busy; width: Math.min(implicitWidth, parent.width)
                                      text: t("Skip this folder and download", "跳过此文件夹并下载"); onClicked: backend.skipModelFolder(s.failure.folder) }
                            FButton { objectName: "manageModelFolders"; visible: s.failure.kind === "model-folder-crowded" && !!s.failure.removable; primary: !!s.failure.offline; enabled: !s.busy; width: Math.min(implicitWidth, parent.width)
                                      text: t("Manage model folders", "管理模型文件夹"); onClicked: backend.manageModelFolder(s.failure.folder) }
                            FButton { objectName: "repairCardButton"; primary: true; visible: !!s.repair_offered; text: t("Repair", "修复"); onClicked: backend.action("repair", false) }
                            // Its environment package is no longer where it was: Repair cannot find it by itself.
                            FButton { objectName: "restoreRuntime"; primary: true; visible: restoreAsked; enabled: !s.busy; width: Math.min(implicitWidth, parent.width)
                                      text: t("Choose environment ZIP…", "选择运行环境包…"); onClicked: backend.browseRestorePackage() }
                            FButton { objectName: "openInstallFolder"; visible: s.failure.kind === "missing-file"; primary: true
                                      text: t("Open install folder", "打开安装目录"); onClicked: backend.openInstallFolder() }
                            // A threat report, a policy or Smart App Control stops the same file again from that folder; a browser
                            // download shows the security software's own way to allow it, so the releases page leads there.
                            FButton { objectName: "latestLauncherPrimary"; visible: updateStartRefused; primary: true
                                      text: t("Download the latest ↗", "下载最新版 ↗"); onClicked: backend.link("https://github.com/FlashML-org/FreeVideo/releases/latest") }
                            FButton { objectName: "openUpdateFolder"; visible: s.failure.kind === "update-start-blocked" && !!s.failure.path; primary: !updateStartRefused
                                      text: t("Open download location", "打开下载位置"); onClicked: backend.openUpdateFolder() }
                            FButton { objectName: "openDeniedFolder"; visible: s.failure.kind === "folder-denied" && !!s.failure.path; primary: true
                                      text: t("Open folder location", "打开所在位置"); onClicked: backend.openDeniedFolder() }
                            FButton { objectName: "latestLauncherLink"; visible: s.failure.kind === "older-launcher" || (s.failure.kind === "update-start-blocked" && !updateStartRefused); flat: true
                                      text: t("Download the latest ↗", "下载最新版 ↗"); onClicked: backend.link("https://github.com/FlashML-org/FreeVideo/releases/latest") }
                            FButton { objectName: "driverDownloadPage"; visible: driverCard; primary: true
                                      text: t("Open driver download page ↗", "打开驱动下载页 ↗")
                                      onClicked: openDriverPage() }
                            // A missing Visual C++ runtime: Microsoft's page, not the installer file itself; the person can fix it, so no report.
                            FButton { objectName: "vcRuntimeLink"; visible: s.failure.kind === "vc-runtime"
                                      text: t("Download runtime ↗", "下载运行库 ↗"); onClicked: openRuntimePage() }
                            FButton { objectName: "exportError"; visible: reportInvited; text: t("Export report", "导出报告"); enabled: s.report.status !== "running"; onClicked: startReportExport() }
                            FButton { id: reportKey; objectName: "reportProblem"; visible: !firstSwitchFailure && s.failure.kind !== "model-folder-crowded" && !diskFailure && !notAFault && !setupStopped && !unsupportedGpu && !driverCard && s.failure.kind !== "port-taken" && s.failure.kind !== "comfy-restart" && s.failure.kind !== "engine-folder-denied" && s.failure.kind !== "folder-name-invalid" && s.failure.kind !== "vc-runtime" && s.failure.kind !== "python-file-blocked"; text: reportOpened(s.error, s.failure.title || "") ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.error, s.failure.title || ""); onClicked: backend.reportProblem(plainText(s.error), plainText(s.failure.title || "")) }
                        }
                        FButton {
                            objectName: "showError"; visible: !notAFault; text: t("Technical details", "技术详情"); flat: true
                            leftPadding: 30; Layout.leftMargin: -16; onClicked: errorDetailsOpen = !errorDetailsOpen
                            Rectangle {
                                x: 14; anchors.verticalCenter: parent.verticalCenter; width: 7; height: 7; color: "transparent"
                                border.width: 0; clip: false
                                rotation: errorDetailsOpen ? 45 : -45
                                Rectangle { anchors.right: parent.right; width: parent.width; height: 1.5; color: theme.muted; anchors.bottom: parent.bottom }
                                Rectangle { anchors.right: parent.right; width: 1.5; height: parent.height; color: theme.muted; anchors.bottom: parent.bottom }
                            }
                        }
                        ScrollView {
                            ScrollBar.vertical: FScrollBar {}
                            ScrollBar.horizontal: FScrollBar {}
                            visible: errorDetailsOpen && !notAFault; Layout.fillWidth: true; Layout.preferredHeight: Math.min(160, errorText.implicitHeight+10); clip: true
                            TextArea { id: errorText; objectName: "failureDetails"; text: s.error; readOnly: true; selectByMouse: true; wrapMode: Text.Wrap; color: theme.muted; font.family: theme.mono; font.pixelSize: theme.micro; background: null; textFormat: TextEdit.PlainText }
                        }
                        Flow {
                            visible: errorDetailsOpen && !notAFault && (!diskFailure || driverCard); Layout.fillWidth: true; spacing: 8
                            FButton { objectName: "copyError"; visible: errorDetailsOpen && !diskFailure && !notAFault; text: t("Copy details", "复制详情"); onClicked: backend.copy(s.error) }
                            // An old driver is the person's own one-step fix: the card shows the card, the driver, the way and the
                            // download page; no report invite or issue key, the report only among the technical details (12-19).
                            FButton { objectName: "driverExportReport"; visible: driverCard && errorDetailsOpen; text: t("Export report", "导出报告"); enabled: s.report.status !== "running"; onClicked: startReportExport() }
                        }
                    }
                }

                FText {
                    objectName: "reportStatus"
                    visible: s.report.status !== "idle" && s.report.status !== "ready"; Layout.fillWidth: true; font.pixelSize: theme.micro
                    color: s.report.status === "error" ? theme.danger : theme.muted
                    text: s.report.status === "running" ? t("Exporting full logs…", "正在导出完整日志…") + (s.report.files > 0 ? t(" · {count} files packed", " · 已打包 {count} 个文件", {count: s.report.files}) : "") :
                        s.report.status === "error" ? t("Export failed: {error}", "导出失败：{error}", {error: s.report.error}) :
                        t("Report saved locally: {path}", "报告已保存到本机：{path}", {path: s.report.path}) +
                        (s.report.collection_errors ? t("\nReport saved with some diagnostic information missing.", "\n报告已保存，部分诊断信息未能收集。") : "")
                }

                ColumnLayout {
                    objectName: "lowPage"; visible: !!low; Layout.fillWidth: true; spacing: shortWindow ? 14 : 20
                    RowLayout {
                        Layout.fillWidth: true; spacing: 0
                        Item { Layout.fillWidth: true }
                        FCard {
                            objectName: "lowCard"; glass: true; Layout.preferredWidth: Math.min(520, page.width); padding: 22; spacing: 14
                            Repeater {
                                model: lowRows
                                delegate: ColumnLayout {
                                    required property var modelData; required property int index
                                    Layout.fillWidth: true; spacing: 14
                                    FDivider { visible: index > 0; Layout.fillWidth: true }
                                    RowLayout {
                                        Layout.fillWidth: true; spacing: 16
                                        FText { text: modelData[0]; color: theme.muted; Layout.alignment: Qt.AlignTop }
                                        ColumnLayout {
                                            Layout.fillWidth: true; spacing: 4
                                            FText { objectName: "lowValue" + index; text: modelData[1]; font.weight: Font.DemiBold; horizontalAlignment: Text.AlignRight; Layout.fillWidth: true }
                                            FText { visible: !!modelData[2]; text: modelData[2]; color: theme.muted; font.pixelSize: theme.micro; horizontalAlignment: Text.AlignRight; Layout.fillWidth: true }
                                        }
                                    }
                                }
                            }
                        }
                        Item { Layout.fillWidth: true }
                    }
                    FButton { objectName: "lowLink"; flat: true; Layout.alignment: Qt.AlignHCenter; Layout.maximumWidth: page.width
                              text: t("See supported graphics cards ↗", "查看支持的显卡 ↗")
                              onClicked: backend.link("https://github.com/FlashML-org/FreeVideo" + (win.uiLanguage.indexOf("zh") === 0 ? "/blob/main/README.zh-CN.md#简介" : "#about")) }
                    ColumnLayout {
                        // Only here: a report can lead to work for a card with little memory; it cannot change the card's generation.
                        objectName: "lowReport"; visible: lowMemory; Layout.fillWidth: true; Layout.topMargin: 8; spacing: 4
                        FText { text: t("Send us the report and we'll tune FreeVideo for your device.", "把报告发给我们，我们会针对你的设备专门优化。"); color: theme.muted
                                font.pixelSize: theme.micro; horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true }
                        FButton { readonly property string title: t("Not enough graphics memory", "显存不足")
                                  readonly property string error: s.error ? plainText(s.error) : low ? "This graphics card has " + low.gb + " GB of graphics memory, which is not enough for FreeVideo (" + low.name + ")" : ""
                                  objectName: "lowReportProblem"; text: reportOpened(error, title) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题")
                                  enabled: !reportOpened(error, title); flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro; Layout.alignment: Qt.AlignHCenter
                                  onClicked: backend.reportProblem(error, title) }
                    }
                }

                ColumnLayout {
                    objectName: "comfyPage"
                    visible: s.page === "comfy" && !low; Layout.fillWidth: true; spacing: shortWindow ? 14 : 20
                    FChoiceRow {
                        objectName: "firstStartChoice"; visible: s.first_start && !low
                        Layout.fillWidth: true
                        FChoice { objectName: "automaticInstall"; glass: true; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                                  text: t("Automatic install", "自动安装"); checked: !firstPickOffline; enabled: !s.busy
                                  detail: t("Installs online; models download when needed.", "联网安装，模型在需要时自动下载。")
                                  onClicked: { firstPickOffline = false; backend.edit("environment_method", "auto") } }
                        FChoice { objectName: "offlineInstall"; glass: true; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                                  text: t("Offline install", "离线包安装"); checked: firstPickOffline; enabled: !s.busy
                                  detailColor: noInternet ? theme.warning : theme.muted
                                  detail: noInternet ? noInternetText : s.offline.runtime_supported === false
                                          ? t("Imports downloaded models; the rest installs online.", "导入已下载的模型包，运行环境联网安装。")
                                          : t("Installs from downloaded packages offline.", "导入已下载的离线包，安装时无需联网。")
                                  onClicked: firstPickOffline = true }
                    }
                    FCard {
                        glass: s.first_start
                        Layout.fillWidth: true; padding: shortWindow ? 16 : 22; spacing: 10
                        RowLayout {
                            objectName: "environmentMethods"; visible: false; Layout.fillWidth: true; spacing: 12
                            FText { text: t("Install method", "安装方式"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                            FSegmented {
                                objectName: "environmentMethod"; Layout.preferredWidth: 340; Layout.maximumWidth: 340; Layout.minimumWidth: 0
                                current: s.form.environment_method; enabled: !s.busy
                                options: [{value: "auto", label: t("Automatic", "自动安装")}, {value: "manual", label: t("Offline packages", "离线包安装")}]
                                onPicked: function(value) { backend.edit("environment_method", value) }
                                Accessible.name: t("Install method", "安装方式")
                            }
                        }
                        FDivider { visible: false; Layout.fillWidth: true; Layout.topMargin: 4; Layout.bottomMargin: 4 }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 4
                            FText { text: t("Install location", "安装位置"); font.weight: Font.DemiBold }
                            FText { objectName: "installLocationNote"; visible: s.first_start; Layout.fillWidth: true; font.pixelSize: theme.micro; color: theme.muted
                                    text: t("FreeVideo and models downloaded later are stored here.", "FreeVideo 及后续下载的模型将保存在此。") }
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 8
                            FField { objectName: "installationPath"; Layout.fillWidth: true; value: s.install_location; placeholderText: t("Choose a folder", "选择文件夹"); enabled: s.can_manage; onEditingFinished: if (text !== s.install_location) backend.edit("destination", text)
                                // Keep the recognizable end visible; hovering reveals the whole path.
                                hoverEnabled: true
                                FToolTip { objectName: "installationPathTooltip"; text: parent.text; delay: 500; visible: parent.hovered && parent.text.length > 0 && !win.dialogShown } }
                            FButton { objectName: "installationBrowse"; text: t("Browse…", "浏览…"); enabled: s.can_manage; implicitHeight: theme.height + 4; onClicked: backend.browse("destination") }
                        }
                        FText { objectName: "installationPathError"; visible: s.field_error.key === "destination" || !!s.location_problem && !s.disk_away && s.location_problem !== diskLine(); text: !visible ? "" : s.field_error.key === "destination" ? s.field_error.message : s.location_problem; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                        RowLayout {
                            objectName: "installDisk"; visible: !!disk && (!!disk.short || !!disk.problem); Layout.fillWidth: true; spacing: 8
                            FIcon { kind: "disk"; ink: disk && (disk.problem || disk.short) ? theme.danger : theme.muted; Layout.preferredWidth: 16; Layout.preferredHeight: 16; Layout.alignment: Qt.AlignVCenter }
                            // A full-width colon carries its own space; pull the value up to it.
                            FText { id: diskLabelText; objectName: "installDiskLabel"; visible: !!diskLabel(); text: diskLabel(); color: theme.muted; font.pixelSize: theme.micro + 1; wrapMode: Text.NoWrap
                                    Layout.alignment: Qt.AlignBaseline; Layout.rightMargin: text.slice(-1) === "：" ? -(8 + Math.round(font.pixelSize / 2) - 2) : -4 }
                            FText { objectName: "installDiskText"; text: diskLine(); color: disk && (disk.problem || disk.short) ? theme.danger : theme.muted; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; Layout.alignment: Qt.AlignBaseline }
                            // The label's right edge lines up with Browse; the hover fill reaches into the card's padding.
                            FButton { objectName: "changeDisk"; visible: s.form.new_comfy && diskChoices.length > 0; enabled: s.can_manage; flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                      leftPadding: 10; rightPadding: 10; Layout.rightMargin: -10; Layout.alignment: Qt.AlignBaseline
                                      text: t("Change disk", "更换硬盘"); onClicked: diskDialogOpen = true }
                        }
                    }
                    FCard {
                        id: runtimeImportCard; objectName: "runtimeImportCard"; visible: manualEnvironment; Layout.fillWidth: true; padding: shortWindow ? 16 : 20; spacing: 10
                        RowLayout {
                            Layout.fillWidth: true
                            FText { text: t("Import environment package", "导入运行环境包"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                            FButton { objectName: "clearRuntime"; visible: usingRuntime; text: t("Use automatic download", "改用自动下载"); flat: true; enabled: !s.busy; onClicked: backend.clearRuntime() }
                        }
                        FText { objectName: "runtimeHelp"; Layout.fillWidth: true; color: theme.muted; font.pixelSize: theme.micro
                            text: usingRuntime ? t("Environment ready. Import the model packages in the next step.", "运行环境已就绪，下一步导入模型包。") : t("Download the Environment ZIP from ModelScope, then import it here. Model packages come next.", "从魔搭下载「运行环境」ZIP，在这里导入。模型包放在下一步。") }
                        Rectangle {
                            id: runtimeBox
                            // 136 high as drawn; taller only when a long language needs the keys one under the other.
                            Layout.fillWidth: true; implicitHeight: Math.max(136, runtimeDropColumn.implicitHeight + 32); radius: theme.radiusMd
                            color: runtimeDrop.containsDrag ? theme.accentSubtle : theme.bg; border.color: runtimeDrop.containsDrag ? theme.accent : theme.sheen
                            DropArea { id: runtimeDrop; objectName: "runtimeDrop"; anchors.fill: parent; enabled: !s.busy
                                onDropped: function(drop) { if (drop.hasUrls) { backend.importPackages(drop.urls); drop.acceptProposedAction() } }
                            }
                            Column {
                                id: runtimeDropColumn
                                anchors.centerIn: parent; spacing: 16; width: parent.width - 32
                                FText { width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; color: usingRuntime ? theme.success : theme.muted
                                    text: usingRuntime ? t("✓ Environment imported", "✓ 运行环境已导入") : t("Drop the Environment ZIP here — no extraction needed", "将「运行环境」ZIP 拖到这里，无需解压") }
                                // Side by side while both fit in the box; one under the other when a language makes them wider.
                                Grid {
                                    id: runtimeKeys
                                    readonly property real together: importRuntime.implicitWidth + (runtimeLinks.length ? 12 + runtimeLinkWidth : 0)
                                    property real runtimeLinkWidth: 0
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    columns: together <= parent.width ? 2 : 1; columnSpacing: 12; rowSpacing: 8; horizontalItemAlignment: Grid.AlignHCenter
                                    FButton { id: importRuntime; objectName: "importRuntime"; text: usingRuntime ? t("Replace package…", "更换环境包…") : t("Choose environment ZIP…", "选择运行环境包…"); enabled: !s.busy; onClicked: backend.browseRuntimePackage() }
                                    Repeater {
                                        model: runtimeLinks
                                        delegate: FButton { required property var modelData; required property int index; objectName: "runtimeShare-" + index; text: t("Download from ModelScope ↗", "从魔搭下载 ↗"); flat: true; onClicked: backend.link(modelData.url)
                                            onImplicitWidthChanged: if (index === 0) runtimeKeys.runtimeLinkWidth = implicitWidth
                                            Component.onCompleted: if (index === 0) runtimeKeys.runtimeLinkWidth = implicitWidth }
                                    }
                                }
                            }
                        }
                        FText { id: runtimeImportNotice; objectName: "runtimeImportNotice"; visible: !!text; text: importNotice; onTextChanged: bringSoon.restart(); color: theme.muted; font.pixelSize: theme.micro + 1; Layout.fillWidth: true }
                        FMeter { visible: ["running", "preparing"].indexOf(s.offline.status) >= 0; Layout.fillWidth: true; fraction: win.fraction(s.offline); active: visible }
                        FText { id: runtimeImportLine; objectName: "runtimeImportLine"; onVisibleChanged: if (visible) bringSoon.restart(); visible: !!s.offline.detail; text: s.offline.detail + (number(s.offline.total) ? " · " + bytes(s.offline.done) + " / " + bytes(s.offline.total) : ""); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FText { visible: s.offline.models > 0; text: t("Model packages also saved for the next step: {count}", "同时导入的模型包将在下一步使用：{count}", {count: s.offline.models}); color: theme.success; font.pixelSize: theme.micro; Layout.fillWidth: true }
                    }
                }

                ColumnLayout {
                    objectName: "modelsPage"
                    visible: s.page === "models"; Layout.fillWidth: true; spacing: 16
                    // One model or the other, never both at once; the one not chosen can be added later in the app.
                    FText { objectName: "installModelHeading"; visible: !!s.model_choice; text: t("Which model to install?", "选择模型"); font.pixelSize: theme.strong; font.weight: Font.DemiBold; Layout.fillWidth: true }
                    FChoiceRow {
                        objectName: "installModelChoice"; visible: !!s.model_choice
                        Layout.fillWidth: true
                        FChoice {
                            objectName: "installVideoModel"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                            text: t("Video generation", "视频生成")
                            detail: "MiniMax H3\u00a0Video" + (checked ? "" : "\n" + t("Can be added later in the app.", "以后可在应用内添加。"))
                            checked: !s.image_only; enabled: !s.busy
                            onClicked: backend.edit("install_model", "video")
                        }
                        FChoice {
                            objectName: "installImageModel"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                            text: t("Image generation", "图像生成")
                            detail: t("MiniMax H3\u00a0Image or Qwen-Image\u00a02.1", "MiniMax H3\u00a0Image 或 Qwen-Image\u00a02.1") + (s.image_installed ? "\n" + t("Installed.", "已安装。") : checked ? "" : "\n" + t("Can be added later in the app.", "以后可在应用内添加。"))
                            checked: !!s.image_only; enabled: !s.busy
                            onClicked: backend.edit("install_model", "image")
                        }
                    }
                    // The image model: one of the two; the other can be added later in the app.
                    FText { objectName: "installImageHeading"; visible: !!s.model_choice && !!s.image_only; text: t("Image model", "图像模型"); font.pixelSize: theme.strong; font.weight: Font.DemiBold; Layout.fillWidth: true }
                    FChoiceRow {
                        objectName: "installImageChoice"; visible: !!s.model_choice && !!s.image_only
                        Layout.fillWidth: true
                        Repeater {
                            model: [{ key: "h3", name: "MiniMax H3\u00a0Image" }, { key: "qwen", name: "Qwen-Image\u00a02.1" }]
                            FChoice {
                                objectName: "installImage_" + modelData.key; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                                text: modelData.name
                                detail: (s.image_models_installed || {})[modelData.key] ? t("Installed.", "已安装。") : checked ? "" : t("Can be added later in the app.", "以后可在应用内添加。")
                                checked: s.form.install_image === modelData.key; enabled: !s.busy
                                onClicked: backend.edit("install_image", modelData.key)
                            }
                        }
                    }
                    FText { visible: !s.image_only && firstModels; text: t("Where should the models come from?", "选择模型来源"); font.pixelSize: theme.strong; font.weight: Font.DemiBold; Layout.fillWidth: true; Layout.topMargin: 6 }
                    FChoiceRow {
                        objectName: "modelSourceChoice"; visible: !s.image_only && firstModels
                        Layout.fillWidth: true
                        FChoice {
                            id: downloadModelsChoice; objectName: "downloadModels"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                            text: t("Download models", "下载模型")
                            detail: t("Downloads all the models needed.", "联网下载所需的全部模型。")
                            checked: !reuseSelected; enabled: !s.busy
                            onClicked: { backend.edit("model_dirs", s.form.model_dirs.filter(function(folder) { return s.own_model_folders.indexOf(folder) < 0 })); rebindModelSource() }
                        }
                        FChoice {
                            id: useFoldersChoice; objectName: "useModelFolders"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                            text: t("Use existing model folders", "使用已有模型文件夹")
                            detail: t("Finds models in subfolders; downloads only what's missing.", "自动匹配子文件夹中的模型，只补齐缺少的文件。")
                            checked: reuseSelected; enabled: !s.busy
                            onClicked: { if (!reuseSelected) backend.browse("model_dirs"); rebindModelSource() }  // cancelled with no folder: stays on 下载模型
                        }
                    }
                    FCard {
                        objectName: "modelLibraries"; visible: !s.image_only && (!firstModels || reuseSelected); Layout.fillWidth: true; padding: 20; spacing: 10
                        GridLayout {
                            // The key goes below a title it would leave no room for on one line.
                            readonly property bool stacked: !firstModels && reuseTitle.implicitWidth + columnSpacing + addFolderKey.implicitWidth > parent.width      // of the card, see imagePackRow
                            Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 10; columns: stacked ? 1 : 2
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 4
                                FText { id: reuseTitle; objectName: "reuseModelsTitle"; visible: !firstModels; text: t("Reuse models · optional", "复用已有模型（可选）"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText { text: !firstModels ? t("Add folders to find matching models in their subfolders.", "添加总目录，自动匹配子文件夹中的模型。") : t("Add the folder that holds your models.", "添加存放模型的总目录。"); color: !firstModels ? theme.muted : theme.text; font.pixelSize: !firstModels ? theme.micro : theme.body; Layout.fillWidth: true }
                            }
                            FButton { id: addFolderKey; objectName: "addModelFolder"; text: t("Add folder", "添加目录"); enabled: s.can_manage; onClicked: backend.browse("model_dirs") }
                        }
                        Repeater {
                            model: s.own_model_folders
                            delegate: Rectangle {
                                id: folderRow
                                required property string modelData; required property int index
                                // The folder a crowded-folder card sent the person to: in view, outlined, its Remove focused.
                                readonly property bool sentHere: modelData === s.focus_model_folder
                                objectName: "modelFolderRow-" + index
                                Layout.fillWidth: true; implicitHeight: s.model_folders_away.length ? (win.narrow ? 72 : 56) : 42; radius: theme.radiusSm; color: theme.bg
                                border.width: sentHere ? 2 : 0; border.color: theme.accent
                                function reveal() {
                                    const flick = scroll.contentItem
                                    const y = folderRow.mapToItem(flick.contentItem, 0, 0).y
                                    flick.contentY = Math.max(0, Math.min(y - (flick.height - folderRow.height) / 2, flick.contentHeight - flick.height))
                                    removeFolderButton.forceActiveFocus(Qt.TabFocusReason)  // the focus ring shows, as for a keyboard
                                }
                                // After the page change has scrolled to the top.
                                Timer { id: revealLater; interval: 60; onTriggered: folderRow.reveal() }
                                onSentHereChanged: if (sentHere) revealLater.restart()
                                Component.onCompleted: if (sentHere) revealLater.restart()
                                RowLayout {
                                    anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 4; spacing: 10
                                    FIcon { kind: "folder"; ink: theme.muted; Layout.preferredWidth: 16; Layout.preferredHeight: 16 }
                                    ColumnLayout {
                                        Layout.fillWidth: true; spacing: 0
                                        FText { text: modelData; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1 }
                                        FText { objectName: "modelFolderAway-" + index; visible: s.model_folders_away.indexOf(modelData) >= 0; text: t("The disk is not connected", "这块硬盘没有连接"); color: theme.warning; font.pixelSize: theme.micro; Layout.fillWidth: true; wrapMode: Text.WordWrap; elide: Text.ElideRight; maximumLineCount: 2 }
                                    }
                                    FButton { id: removeFolderButton; objectName: "removeModelFolder-" + index; text: t("Remove", "移除"); flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro; enabled: !s.busy; onClicked: backend.removeFolder(s.form.model_dirs.indexOf(modelData)) }
                                }
                            }
                        }
                    }
                    RowLayout {
                        visible: usingRuntime; Layout.fillWidth: true
                        FText { objectName: "runtimeReadyOnModels"; text: t("✓ Environment ready · now the models", "✓ 运行环境已就绪 · 接下来准备模型"); color: theme.success; Layout.fillWidth: true }
                        FButton { text: t("Change", "更改"); flat: true; enabled: !s.busy; onClicked: backend.action("back", false) }
                    }
                    FText { visible: !s.image_only && !firstModels; text: usingRuntime ? t("Where should the models come from?", "选择模型来源") : t("How would you like to get the rest?", "选择下载方式"); font.pixelSize: theme.strong; font.weight: Font.DemiBold; Layout.fillWidth: true; Layout.topMargin: 6 }
                    FChoiceRow {
                        // MiniMax H3 Image downloads by itself; the offline packages hold the video model.
                        objectName: "modelMethodChoice"; visible: !s.image_only && !firstModels
                        Layout.fillWidth: true
                        FChoice {
                            objectName: "automaticMethod"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                            text: t("Automatic download", "自动下载")
                            detail: usingRuntime ? t("Download the models into this offline installation.", "把模型下载到这个离线安装里。") : t("Download only what's missing.", "自动补齐缺少的文件。")
                            checked: !offlineSelected; enabled: !s.busy
                            onClicked: backend.edit("model_method", "auto")
                        }
                        FChoice {
                            objectName: "offlineMethod"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                            text: t("Offline packages", "离线包安装")
                            detail: t("Download from Quark or the web, then import.", "从夸克或网页下载后导入。")
                            checked: offlineSelected; enabled: !s.busy
                            onClicked: backend.edit("model_method", "manual")
                        }
                    }
                    FCard {
                        objectName: "automaticDownloadCard"; visible: !offlineSelected; reveal: true; Layout.fillWidth: true; padding: 20; spacing: 6
                        RowLayout {
                            Layout.fillWidth: true; spacing: 12
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 4
                                FText { text: t("Download source", "下载源"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                            }
                            FButton { objectName: "downloadSource"; text: s.source_name + "  ›"; flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: { settingsTab = "downloads"; settingsOpen = true } }
                        }
                        FText { visible: usingRuntime; text: t("An interrupted download resumes; downloaded files are kept.", "下载中断后可以接着下载，已下载的文件不会丢。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FMeter { visible: usingRuntime && s.offline.status === "downloading"; Layout.fillWidth: true; fraction: win.fraction(s.offline); active: visible }
                        FText { visible: usingRuntime && s.offline.status === "downloading"; text: t("Downloading models", "下载模型") + (number(s.offline.total) ? " · " + bytes(s.offline.done) + " / " + bytes(s.offline.total) : ""); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                    }
                    FCard {
                        id: offlineImportCard; objectName: "offlineImportCard"; visible: offlineSelected; reveal: true; Layout.fillWidth: true; padding: 20; spacing: 14
                        GridLayout {
                            Layout.fillWidth: true; columns: win.compact ? 1 : 2; columnSpacing: 24; rowSpacing: 18
                            ColumnLayout {
                                Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop; spacing: 10
                                FText { text: t("1. Download your packages", "1. 下载离线包"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                Repeater {
                                    model: cloudLinks
                                    delegate: FButton { required property var modelData; required property int index; objectName: "offlineShare-" + index; text: t("Download model packs from Quark ↗", "从夸克下载模型包 ↗"); Layout.maximumWidth: parent.width; onClicked: backend.link(modelData.url) }
                                }
                                Repeater {
                                    // The Environment ZIP of this version is on the release mirror, not on the Quark share.
                                    model: s.offline.runtime_needed && s.offline.runtime_supported ? runtimeLinks : []
                                    delegate: FButton { required property var modelData; required property int index; objectName: "offlineRuntimeShare-" + index; text: t("Download environment from ModelScope ↗", "从魔搭下载运行环境 ↗"); Layout.maximumWidth: parent.width; onClicked: backend.link(modelData.url) }
                                }
                                FText { objectName: "offlinePackageGuide"; text: noInternet ? noInternetText : holdNames(s.offline.guide); color: noInternet ? theme.warning : theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                FButton { objectName: "otherModelLinks"; text: downloads.copy.title + "  ›"; flat: true; enabled: !s.busy; implicitHeight: theme.heightSm; leftPadding: 0; font.pixelSize: theme.micro + 1; onClicked: { backend.setDownloadScope("video"); modelInfoOpen = true } }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop; spacing: 10
                                FText { text: t("2. Import when downloaded", "2. 下载完成后导入"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                Rectangle {
                                    Layout.fillWidth: true; implicitHeight: Math.max(130, dropContents.implicitHeight + 32); radius: theme.radiusMd
                                    color: packageDrop.containsDrag ? theme.accentSubtle : theme.bg
                                    border.color: packageDrop.containsDrag ? theme.accent : theme.sheen; border.width: packageDrop.containsDrag ? 2 : 1
                                    DropArea {
                                        id: packageDrop; objectName: "packageDrop"; anchors.fill: parent; enabled: !s.busy && !noInternet
                                        onDropped: function(drop) { if (drop.hasUrls) { backend.importPackages(drop.urls); drop.acceptProposedAction() } }
                                    }
                                    ColumnLayout {
                                        id: dropContents; anchors.centerIn: parent; width: parent.width - 28; spacing: 10
                                        FIcon { kind: "download"; ink: packageDrop.containsDrag ? theme.accent : theme.muted; Layout.alignment: Qt.AlignHCenter; Layout.preferredWidth: 22; Layout.preferredHeight: 22 }
                                        FText { text: t("Drop model ZIPs here — no extraction needed", "将模型 ZIP 拖到这里，无需解压"); Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; font.pixelSize: theme.micro; color: theme.muted }
                                        FButton { objectName: "importPackages"; text: t("Choose model packages…", "选择模型包…"); enabled: !s.busy && !noInternet; Layout.alignment: Qt.AlignHCenter; Layout.maximumWidth: parent.width; implicitHeight: theme.height; onClicked: backend.browsePackages() }
                                    }
                                }
                            }
                        }
                        FText { id: offlineImportNotice; objectName: "offlineImportNotice"; visible: !!text; text: importNotice; onTextChanged: bringSoon.restart(); color: theme.muted; font.pixelSize: theme.micro + 1; Layout.fillWidth: true }
                        FMeter { visible: ["running", "preparing"].indexOf(s.offline.status) >= 0; Layout.fillWidth: true; fraction: win.fraction(s.offline); active: visible }
                        FText { id: offlineImportLine; objectName: "offlineImportLine"; onVisibleChanged: if (visible) bringSoon.restart(); visible: !!s.offline.detail; text: s.offline.detail + (number(s.offline.total) ? " · " + bytes(s.offline.done) + " / " + bytes(s.offline.total) : ""); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                    }
                    FCard {
                        objectName: "aheadCard"
                        visible: !manualEnvironment && !offlineSelected && !s.image_only; Layout.fillWidth: true; padding: 16; spacing: 12
                        FText { text: t("Download ahead", "提前下载"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 14
                            FCheck {
                                objectName: "samplingCaches"; Layout.fillWidth: true
                                text: t("Sampling data for all quality levels", "全部质量档位的采样数据")
                                checked: !!s.form.sampling_caches; enabled: !s.busy
                                onToggled: backend.edit("sampling_caches", checked)
                            }
                            FText { objectName: "samplingCachesSize"; color: theme.muted; text: win.sizeAndTime(s.sampling_cache_bytes) }
                        }
                        RowLayout {
                            objectName: "promptModelRow"
                            visible: !!s.prompt_model && !s.prompt_model.ready && !s.prompt_model.checking && !s.prompt_model.unavailable
                            Layout.fillWidth: true; spacing: 14
                            FCheck {
                                objectName: "promptModelSwitch"; Layout.fillWidth: true
                                text: t("Prompt enhancer model", "提示词增强模型")
                                checked: !!s.form.prompt_model && s.prompt_model.enough_disk; enabled: !s.busy && s.prompt_model.enough_disk
                                onToggled: backend.edit("prompt_model", checked)
                            }
                            FText {
                                objectName: "promptModelSize"; color: theme.muted
                                text: s.prompt_model.enough_disk ? win.sizeAndTime(s.prompt_model.total_bytes) : win.gb(s.prompt_model.total_bytes) + " · " + t("Not enough disk space", "磁盘空间不足")
                            }
                        }
                        RowLayout {
                            objectName: "imageModelCard"
                            visible: Qt.platform.os !== "osx" && !!s.image_pack && s.image_pack.total_bytes > 0 && s.image_pack.state !== "ready"
                            Layout.fillWidth: true; spacing: 14
                            FCheck {
                                objectName: "imageModelSwitch"; Layout.fillWidth: true
                                text: t("Image generation models", "图像生成模型")
                                checked: !!s.form.image_model && s.image_pack.enough_disk; enabled: !s.busy && s.image_pack.enough_disk
                                onToggled: backend.edit("image_model", checked)
                            }
                            FText {
                                objectName: "imageModelSize"; color: theme.muted
                                text: s.image_pack.enough_disk ? win.sizeAndTime(s.image_pack.total_bytes) : win.gb(s.image_pack.total_bytes) + " · " + t("Not enough disk space", "磁盘空间不足")
                            }
                        }
                    }
                    ImportedPackages { objectName: "modelsStepImported"; Layout.fillWidth: true }
                }

                FCard {
                    visible: s.page === "progress" && !low && (s.busy || s.status === "review"); reveal: true
                    Layout.fillWidth: true; padding: 22; spacing: 14
                    RowLayout {
                        Layout.fillWidth: true; spacing: 16
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 4
                            FText { text: s.status === "review" ? t("Installation details", "安装内容") : s.overall.label || s.progress.label || t("Checking your installation", "正在检查安装"); font.pixelSize: theme.strong + 1; font.weight: Font.DemiBold; Layout.fillWidth: true }
                            // The plan's line (GPU, download, disk peak) belongs to the review; while installing,
                            // the step line already gives the download, so the card does not repeat it.
                            FText { objectName: "planSummary"; visible: !!s.summary && !s.busy; text: s.summary; color: theme.muted; font.pixelSize: theme.micro + 1; Layout.fillWidth: true }
                            // Model files found in the folders given and checked, and what is still to download (the download list's own two lines).
                            FText { objectName: "planReuse"; visible: s.status === "review" && !s.busy && downloads.available && !!downloads.reused
                                    text: downloads.reused + " · " + downloads.total; color: theme.success; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; wrapMode: Text.Wrap }
                        }
                        FText { visible: s.busy; opacity: overallMeter.known ? 1 : 0; Behavior on opacity { NumberAnimation { duration: 200 } } text: Math.round(overallMeter.shown*100)+"%"; font.features: { "tnum": 1 }; font.pixelSize: 28; font.weight: Font.DemiBold; font.letterSpacing: -0.5; Layout.alignment: Qt.AlignTop }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 10; visible: s.busy
                        FMeter { id: overallMeter; objectName: "overallProgress"; Layout.fillWidth: true; fraction: win.fraction(s.overall); active: s.busy }
                        // One percentage on the card and no step counts. The time row holds at most two times:
                        // the elapsed time and, while something downloads, one estimate of what is left.
                        RowLayout {
                            Layout.fillWidth: true; spacing: 20; visible: !!s.elapsed
                            // A first installation that waits for the network says so here, beside the time: the card keeps its height.
                            FText {
                                objectName: "offlineText"; text: s.offline_text || ""; opacity: text ? 1 : 0
                                Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; font.pixelSize: theme.micro; color: theme.muted; wrapMode: Text.Wrap
                                Accessible.role: text ? Accessible.AlertMessage : Accessible.StaticText; Accessible.name: text
                            }
                            FText { objectName: "elapsedText"; Layout.alignment: Qt.AlignTop; text: t("Elapsed {time}", "已用时 {time}", {time: s.elapsed}); font.pixelSize: theme.micro; color: theme.muted }
                            FText { objectName: "remainingText"; Layout.alignment: Qt.AlignTop; visible: !!remainingText; text: remainingText; font.pixelSize: theme.micro; color: theme.muted }
                        }
                        Rectangle { visible: !!stepText; Layout.fillWidth: true; Layout.topMargin: 4; Layout.bottomMargin: 4; height: 1; color: theme.border }
                        // The step's numbers are in this one line; the bar under it shows the same progress without numbers.
                        FText { objectName: "stepText"; text: stepText; visible: !!stepText; Layout.fillWidth: true; font.pixelSize: theme.micro + 1 }
                        FMeter { objectName: "stepProgress"; visible: !!stepText; present: win.fraction(s.progress) >= 0; Layout.fillWidth: true; fraction: win.fraction(s.progress); active: s.busy && present; subdued: true }
                    }
                    ColumnLayout {
                        visible: s.status === "review"; Layout.fillWidth: true; spacing: 12
                        GridLayout {
                            objectName: "reviewFolders"; visible: !!(s.review.comfy || s.review.engine); Layout.fillWidth: true; columns: win.narrow ? 1 : 2; columnSpacing: 16; rowSpacing: win.narrow ? 2 : 8
                            // Narrow: one column, each label tight over its folder and the pairs 8 px apart, so a label never reads as the
                            // value above it. A folder not known yet shows neither its label nor an empty line.
                            FText { objectName: "reviewComfyLabel"; visible: !!s.review.comfy; text: t("Creations and media", "作品和素材"); color: theme.muted; font.pixelSize: theme.micro + 1 }
                            FText { objectName: "reviewComfy"; visible: !!s.review.comfy; text: s.review.comfy; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1; wrapMode: Text.NoWrap }
                            FText { objectName: "reviewEngineLabel"; visible: !!s.review.engine; text: "FreeVideo"; color: theme.muted; font.pixelSize: theme.micro + 1; Layout.topMargin: win.narrow && !!s.review.comfy ? 8 : 0 }
                            FText { objectName: "reviewEngine"; visible: !!s.review.engine; text: s.review.engine; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1; wrapMode: Text.NoWrap }
                        }
                        Rectangle { visible: !!(s.review.comfy || s.review.engine); Layout.fillWidth: true; height: 1; color: theme.border }
                        ColumnLayout {
                            objectName: "replaceModels"
                            visible: s.review.replace_models.length > 0; Layout.fillWidth: true; spacing: 8
                            Repeater {
                                model: s.review.replace_models
                                delegate: ColumnLayout {
                                    id: replacement
                                    required property int index
                                    required property var modelData
                                    Layout.fillWidth: true; spacing: 4
                                    FText {
                                        objectName: "replaceModel-" + replacement.index
                                        text: replacement.modelData.text.replace(/(\d) (GB|MB)/g, "$1\u00a0$2"); font.pixelSize: theme.micro + 1; Layout.fillWidth: true
                                    }
                                    FText {
                                        objectName: "replaceModelPath-" + replacement.index
                                        text: replacement.modelData.path; color: theme.muted; font.pixelSize: theme.micro
                                        wrapMode: Text.WrapAnywhere; Layout.fillWidth: true
                                    }
                                }
                            }
                        }
                        FCheck { id: installConsent; objectName: "installConsent"; text: s.consent; checked: accepted; enabled: !s.setup_job_wait; onToggled: accepted = checked; Layout.fillWidth: true }
                        FButton { objectName: "planLicensesButton"; text: t("View licenses", "查看许可证"); flat: true; implicitHeight: theme.heightSm - 2; leftPadding: 32; font.pixelSize: theme.micro + 1; onClicked: licensesOpen = true }
                    }
                }

                FCard {
                    // The environment-only first install lists no model: none is downloaded there (the Models page adds them).
                    objectName: "progressModels"; Layout.fillWidth: true; visible: s.page === "progress" && !low && !envOnly
                    padding: 20; spacing: 0
                    Repeater {
                        // Keep the rows alive when counters or elapsed time change.
                        // Replacing a JS-array model recreates every meter and
                        // restarts its fill animation on each status refresh.
                        model: s.models.length
                        delegate: ColumnLayout {
                            required property int index
                            property var modelData: win.s.models[index]
                            Layout.fillWidth: true; spacing: 10
                            Rectangle { visible: index > 0; Layout.fillWidth: true; height: 1; color: theme.border; Layout.topMargin: 14; Layout.bottomMargin: 12 }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 14
                                Rectangle {
                                    implicitWidth: 38; implicitHeight: 38; radius: theme.radiusSm
                                    color: modelData.state === "ready" ? theme.successSubtle : theme.raised
                                    FIcon { anchors.centerIn: parent; width: 20; height: 20; ink: modelData.state === "ready" ? theme.success : theme.accent; kind: modelData.id === "text" ? "text" : modelData.id === "decoder" ? "decoder" : "video" }
                                }
                                ColumnLayout {
                                    spacing: 3; Layout.fillWidth: true
                                    FText { text: modelData.title; font.weight: Font.DemiBold; Layout.fillWidth: true }
                                    FText { text: modelData.detail; font.pixelSize: theme.micro; Layout.fillWidth: true; color: modelData.state === "ready" ? theme.success : theme.muted }
                                }
                                // What this group downloads, as in the plan; nothing for one already here.
                                FText { objectName: "modelSize-" + modelData.id; visible: modelData.download > 0; text: t("{size} to download", "需要下载 {size}", {size: bytes(modelData.download).replace(" ", "\u00a0")}); font.pixelSize: theme.micro; color: theme.muted; font.features: { "tnum": 1 } }
                                FButton { objectName: "modelFiles-" + modelData.id; text: downloads.copy.title + "  ›"; implicitHeight: theme.heightSm; flat: true; font.pixelSize: theme.micro + 1; visible: s.form.model_method === "manual" && modelData.links !== false; onClicked: { backend.setDownloadScope(modelData.id === "image" ? "image" : "video"); modelInfoOpen = true } }
                            }
                        }
                    }
                }

                ColumnLayout {
                    objectName: "launcherPage"
                    visible: s.page === "launcher"; Layout.fillWidth: true; spacing: 16
                    FCard {
                        id: updateBanner; objectName: "updateBanner"
                        visible: (updateOffered && !(s.update.with_repair && !s.update.candidate)) || (!!s.update.phase && s.update.phase !== "review")
                        reveal: true; Layout.fillWidth: true; padding: 22; spacing: 10
                        color: theme.accentSubtle; border.color: theme.accentDim
                        RowLayout {
                            Layout.fillWidth: true; spacing: 14
                            FIcon { kind: "download"; ink: theme.accent; Layout.preferredWidth: 22; Layout.preferredHeight: 22 }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { objectName: "updateHeadline"; text: updateHeadline(); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText { objectName: "updateExplanation"; visible: text !== ""; text: updateExplanation(); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            }
                            FButton { objectName: "cancelUpdateButton"; visible: s.update.phase === "waiting"; flat: true; text: t("Cancel update", "取消更新"); onClicked: { manualUpdate = false; backend.dismissUpdate() } }
                            FButton {
                                // Repair and opening FreeVideo come first; the banner's colour already marks the update.
                                id: engineUpdate; objectName: "engineUpdateButton"; primary: !s.repair_offered && s.status !== "open" && !(updateFirst && !s.retry_kind); visible: !s.update.phase; enabled: !s.busy
                                text: s.update.status === "error" ? t("Retry update", "重试更新") : s.update.status === "ready" && s.update.candidate ? t("Restart & update", "重启并更新") : s.update.manual && s.update.candidate ? t("Download ↗", "去下载 ↗") : t("Update now", "立即更新")
                                onClicked: { manualUpdate = !!s.update.candidate && !s.update.manual; backend.update("") }
                            }
                        }
                        FMeter { visible: s.update.phase === "downloading"; Layout.fillWidth: true; fraction: s.update.progress && s.update.progress.total ? s.update.progress.done / s.update.progress.total : -1; active: visible }
                        FText { visible: !s.update.phase && !!text; text: releaseSummary(availableRelease); Layout.fillWidth: true; color: theme.muted; font.pixelSize: theme.micro }
                        FButton { objectName: "updateBannerNews"; text: t("What's new", "更新内容"); flat: true; flushLeft: true; visible: !s.update.phase && !!availableRelease; implicitHeight: theme.heightSm; onClicked: releaseNotesOpen = true }
                        FButton { objectName: "updateBannerManualDownload"; text: t("Download from the release page ↗", "去发布页手动下载 ↗"); flat: true; flushLeft: true; visible: s.update.status === "error" && !!s.update.release_page; implicitHeight: theme.heightSm; onClicked: backend.link(s.update.release_page) }
                        FButton { objectName: "updateBannerReport"; text: reportOpened(s.update.error, t("Update", "更新")) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.update.error, t("Update", "更新")); flat: true; flushLeft: true; visible: s.update.status === "error" && !!s.update.error; implicitHeight: theme.heightSm; onClicked: backend.reportProblem(plainText(s.update.error), plainText(t("Update", "更新"))) }
                    }
                    FCard {
                        objectName: "modelUpgradeCard"
                        visible: upgradeShown
                        reveal: true; Layout.fillWidth: true; padding: 22; spacing: 10
                        color: upgrade.status === "failed" || upgrade.status === "low-disk" ? theme.surface : theme.accentSubtle
                        border.color: upgrade.status === "failed" || upgrade.status === "low-disk" ? theme.border : theme.accentDim
                        GridLayout {
                            // A narrow window puts the buttons under the words, so the words keep the card's width.
                            Layout.fillWidth: true; columnSpacing: 14; rowSpacing: 10; columns: win.narrow ? 2 : 3
                            FIcon { Layout.row: 0; Layout.column: 0; kind: upgrade.status === "releasable" ? "folder" : upgrade.status === "complete" && upgradeForFast ? "check" : "download"; ink: upgrade.status === "failed" ? theme.muted : theme.accent; Layout.preferredWidth: 22; Layout.preferredHeight: 22 }
                            ColumnLayout {
                                Layout.row: 0; Layout.column: 1; Layout.fillWidth: true; spacing: 2
                                FText { objectName: "modelUpgradeHeadline"; text: upgradeHeadline(); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText { objectName: "modelUpgradeText"; visible: text !== ""; text: upgradeExplanation(); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                            }
                            Flow {
                                // Under the words in a narrow window, wrapping inside the card's width (three buttons in a failed
                                // state do not fit one line at 400 px); beside them, one line as wide as the visible buttons.
                                objectName: "modelUpgradeActions"; spacing: 14
                                readonly property real contentWidth: {
                                    var width = 0, shown = 0
                                    for (var i = 0; i < children.length; i++)
                                        if (children[i].visible) { width += children[i].implicitWidth; shown++ }
                                    return width + Math.max(0, shown - 1) * spacing
                                }
                                Layout.row: win.narrow ? 1 : 0; Layout.column: win.narrow ? 1 : 2
                                Layout.fillWidth: win.narrow; Layout.preferredWidth: win.narrow ? 0 : contentWidth
                                Layout.preferredHeight: implicitHeight; Layout.alignment: win.narrow ? Qt.AlignLeft : Qt.AlignVCenter
                                // The main button is listed first: under the words (narrow) it leads, left to right, and a
                                // frameless button that starts a row has its words at the same left edge (flushLeft keeps its
                                // width, so the rows do not move); beside the words the line runs right to left, so it reads as
                                // before, the main button last.
                                layoutDirection: win.narrow ? Qt.LeftToRight : Qt.RightToLeft
                            FButton { objectName: "modelUpgradeRoom"; visible: upgrade.status === "low-disk"; text: t("Clean up…", "清理…"); onClicked: showFiles() }
                            FButton {
                                objectName: "modelUpgradeButton"; primary: true
                                visible: upgrade.status === "available" || upgrade.status === "releasable"
                                         || (upgrade.status === "failed" && (upgrade.step === "download" || upgrade.step === "release" || (upgrade.step === "switch" && upgrade.kept)))
                                enabled: s.can_manage && !upgrade.busy
                                text: upgrade.status === "failed" ? t("Try again", "重试") : upgrade.status === "releasable" ? t("Remove…", "删除…")
                                      : upgradeForFast ? t("Switch model", "更换模型") : t("Download & upgrade", "下载并升级")
                                onClicked: upgrade.status === "releasable" ? releaseConfirm = true : backend.upgradeModel()
                            }
                            FButton { objectName: "modelUpgradeReport"; visible: upgrade.status === "failed"; flat: true; flushLeft: win.narrow && x === 0; text: reportOpened(upgradeReportText(), t("Model upgrade", "模型升级")) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(upgradeReportText(), t("Model upgrade", "模型升级")); onClicked: backend.reportProblem(plainText(upgradeReportText()), plainText(t("Model upgrade", "模型升级"))) }
                            FButton { objectName: "modelUpgradeStop"; visible: upgrade.status === "downloading"; flat: true; flushLeft: win.narrow && x === 0; text: t("Stop download", "停止下载"); onClicked: backend.cancelModelUpgrade() }
                            FButton { objectName: "modelUpgradeLater"; visible: ["available", "low-disk", "releasable", "complete", "failed"].indexOf(upgrade.status) >= 0; flat: true; flushLeft: win.narrow && x === 0
                                      text: upgrade.status === "complete" || upgrade.status === "low-disk" ? t("Close", "关闭") : t("Later", "稍后"); onClicked: backend.dismissModelUpgrade() }
                            }
                        }
                        FMeter {
                            // Waiting for the user to close ComfyUI or to resume a paused queue is not progress.
                            objectName: "modelUpgradeMeter"
                            visible: ["downloading", "downloaded", "switching", "releasing"].indexOf(upgrade.status) >= 0 && upgrade.waiting !== "comfy" && !(upgrade.status === "downloaded" && upgrade.held); Layout.fillWidth: true; active: visible
                            fraction: upgrade.status === "downloading" && upgrade.progress && upgrade.progress.fraction !== null && upgrade.progress.fraction !== undefined ? upgrade.progress.fraction : -1
                        }
                    }
                    FCard {
                        // A failed start is told once, by the problem card above; this card is for every other state.
                        objectName: "statusCard"; visible: !(s.status === "failed" && !!s.error); border.color: deviceCheck ? theme.warning : theme.border
                        Layout.fillWidth: true; padding: 22; spacing: 18
                        GridLayout {
                            id: statusHead
                            objectName: "statusHead"
                            // Every title in English and Chinese and as this language shows it, measured in the title's own font: when the longest one no longer fits
                            // beside the icon, the icon moves above it so the title keeps one line, whatever the state.
                            readonly property var titleTexts: ["FreeVideo is ready", "FreeVideo 已就绪", "Startup interrupted", "启动未完成", "Starting FreeVideo", "正在启动 FreeVideo", "FreeVideo stopped", "FreeVideo 已停止", "Restart FreeVideo", "请重启 FreeVideo", "Ready to launch", "准备就绪", "Stopping FreeVideo", "正在停止 FreeVideo", "Restarting…", "正在重新启动…"]
                            readonly property var shownTitles: [t("FreeVideo is ready", "FreeVideo 已就绪"), t("Startup interrupted", "启动未完成"), t("Starting FreeVideo", "正在启动 FreeVideo"),
                                t("FreeVideo stopped", "FreeVideo 已停止"), t("Restart FreeVideo", "请重启 FreeVideo"), t("Ready to launch", "准备就绪"), t("Stopping FreeVideo", "正在停止 FreeVideo"), t("Restarting…", "正在重新启动…")]
                            readonly property real titleNeed: { var f = statusTitle.font; return Math.max.apply(null, titleTexts.concat(shownTitles).concat([t("Check needed", "需要重新检查")]).map(function(x) { return Math.ceil(titleMetrics.advanceWidth(x)) })) }
                            // While it starts or stops the title says it all; a restart keeps the line's place, unseen, as the card stays as it is.
                            readonly property bool startingOrStopping: !s.restarting && (!!s.stopping || s.busy && ["open", "failed", "restart-required"].indexOf(s.status) < 0)
                            readonly property bool stacked: titleNeed + 64 + columnSpacing > parent.width      // of the card, see imagePackRow
                            FontMetrics { id: titleMetrics; font: statusTitle.font }
                            columns: stacked ? 1 : 2; columnSpacing: 20; rowSpacing: 14; Layout.fillWidth: true
                            Item {
                                objectName: "statusIcon"
                                Layout.preferredWidth: 64; Layout.preferredHeight: 64
                                Image { anchors.fill: parent; visible: !deviceCheck; source: "../assets/icon.png"; sourceSize.width: 128; sourceSize.height: 128 }
                                FIcon { x: statusHead.stacked ? 0 : (parent.width - width) / 2; anchors.verticalCenter: parent.verticalCenter; width: 40; height: 40; visible: deviceCheck; kind: "warning"; ink: theme.warning }
                                // Ready: a check settles onto the icon.
                                Rectangle {
                                    width: 24; height: 24; radius: 12; color: theme.success
                                    border.width: 3; border.color: theme.surface
                                    x: parent.width - width + 4; y: parent.height - height + 4
                                    scale: s.status === "open" && !s.restarting ? 1 : 0; visible: scale > 0
                                    Behavior on scale { NumberAnimation { duration: 380; easing.type: Easing.OutBack } }
                                    FText { anchors.centerIn: parent; text: "✓"; color: theme.bg; font.pixelSize: 12; font.weight: Font.Bold }
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 6
                                // A failed start stays failed while another task (an import, a cleanup) runs: the controller's own tasks clear it first.
                                FText { id: statusTitle; objectName: "statusTitle"; readonly property int titleIndex: s.restarting ? 7 : s.stopping ? 6 : s.status === "open" ? 0 : s.status === "failed" ? 1 : s.busy ? 2 : s.status === "restart-required" && s.engine_exit_text ? 3 : s.status === "restart-required" ? 4 : 5
                                    text: deviceCheck ? t("Check needed", "需要重新检查") : win.checkingNewModel && s.busy ? t("FreeVideo starts automatically when the check is done", "检查完成后自动启动 FreeVideo") : statusHead.shownTitles[titleIndex]; font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText { objectName: "statusDetail"; visible: deviceCheck || !(win.checkingNewModel && s.busy) && !statusHead.startingOrStopping; opacity: s.restarting && !deviceCheck ? 0 : 1; Accessible.ignored: !!s.restarting      // restarting: no address, its line is kept so the card does not move
                                    text: deviceCheck ? deviceChangeSentence() : s.restarting ? s.url || " " : win.checkingNewModel && s.busy ? "" : s.status === "open" ? s.url : s.status === "restart-required" && s.engine_exit_text ? holdNames(s.engine_exit_text) : s.status === "restart-required" ? t("Restart FreeVideo after the update, then choose \"Connect again\".", "更新后需重启 FreeVideo，再点“重新连接”。") : s.status === "failed" ? t("FreeVideo did not start. See the message above.", "FreeVideo 未能启动，原因见上方。") : t("Your models and environment are connected.", "已连接模型与运行环境。"); color: theme.muted; Layout.fillWidth: true
                                    // On a narrow window the address stays one line; the middle gives way so the host and the language tail stay readable.
                                    wrapMode: win.narrow && (s.status === "open" || !!s.restarting) ? Text.NoWrap : Text.Wrap; elide: win.narrow && (s.status === "open" || !!s.restarting) ? Text.ElideMiddle : Text.ElideNone }
                                FText { objectName: "portMovedNote"; visible: s.status === "open" && s.port_from > 0 && !s.restarting; text: t("Port %1 is in use by another program, so FreeVideo now uses port %2 and will keep using this address.", "端口 %1 已被其他程序占用，FreeVideo 改用端口 %2，以后也使用这个地址。").arg(s.port_from).arg(s.port_to); font.pixelSize: 13; color: theme.muted; wrapMode: Text.WordWrap; Layout.fillWidth: true; Layout.topMargin: -2 }
                                FText { objectName: "coreRepairNote"; visible: s.core_repair_needed; Layout.fillWidth: true; wrapMode: Text.Wrap; text: t("Parts a plugin changed are not repaired yet.", "插件改动过的组件还没修复好。"); font.pixelSize: 13; color: theme.warning }
                            }
                        }
                        FButton { objectName: "coreRepairButton"; visible: s.core_repair_needed; primary: true; Layout.leftMargin: statusHead.stacked ? 0 : 64 + statusHead.columnSpacing; text: t("Repair", "修复"); enabled: s.can_repair; onClicked: backend.action("repair", false) }
                        FButton { objectName: "deviceChangeCheck"; visible: deviceCheck; primary: true; Layout.leftMargin: statusHead.stacked ? 0 : 64 + statusHead.columnSpacing; text: t("Check again", "重新检查"); enabled: s.can_repair; onClicked: backend.action("repair", false) }
                        FMeter { objectName: "statusMeter"; visible: s.busy; present: s.status !== "failed"; Layout.fillWidth: true; fraction: win.fraction(s.overall); active: present }
                        Flow {
                            // Wraps in a narrow window: the buttons do not fit one line at 400 px.
                            visible: s.status === "open" && !s.stopping || !!s.restarting; enabled: !s.restarting; Layout.fillWidth: true; spacing: 8
                            Layout.leftMargin: statusHead.stacked ? 0 : 64 + statusHead.columnSpacing
                            FButton { text: t("Copy address", "复制地址"); onClicked: backend.copy(s.url) }
                            // A frameless button that starts a row has its words at the row's left edge.
                            FButton { objectName: "showTerminalButton"; text: t("Show terminal", "查看终端"); flat: true; flushLeft: x === 0
                                      onClicked: terminalOpen = true }
                            FButton { objectName: "restartEngine"; visible: !!s.can_stop_engine || !!s.restarting; text: t("Restart", "重新启动"); flat: true; flushLeft: x === 0; onClicked: askStop(true) }
                            FButton { objectName: "stopEngine"; visible: !!s.can_stop_engine || !!s.restarting; text: t("Stop FreeVideo", "停止 FreeVideo"); flat: true; flushLeft: x === 0; onClicked: askStop() }
                        }
                        Repeater {
                            model: (s.access_links || []).slice(0, 1)
                            delegate: ColumnLayout {
                                required property string modelData
                                Layout.fillWidth: true; spacing: 6
                                FText { objectName: "lanAccessLinkLabel"; text: t("LAN access", "局域网访问"); color: theme.muted; font.pixelSize: theme.micro }
                                RowLayout {
                                    Layout.fillWidth: true; spacing: 8
                                    FField { objectName: "lanAccessLink"; Layout.fillWidth: true; readOnly: true; text: modelData; onTextChanged: cursorPosition = 0; Component.onCompleted: cursorPosition = 0 }
                                    FButton { objectName: "copyLanAccessLink"; text: t("Copy link", "复制链接"); onClicked: { backend.copy(modelData); if (s.form.lan_moved) backend.edit("lan_moved", false) } }
                                }
                                RowLayout {
                                    objectName: "lanMovedHint"; visible: !!s.form.lan_moved; Layout.fillWidth: true; Layout.topMargin: 2; spacing: 8
                                    // Each half stays whole: a narrow window starts a new line after the comma, not inside a word.
                                    Flow {
                                        Layout.fillWidth: true
                                        FText { text: t("On other devices, open the link above. ", "其他设备请改用上面的链接打开，"); color: theme.muted; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width) }
                                        FText { text: t("The old address no longer works.", "以前的地址不能再用。"); color: theme.muted; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width) }
                                    }
                                    // The sign's right edge meets the key above; its ground reaches 11 px past it.
                                    FButton { objectName: "lanMovedClose"; text: "×"; flat: true; implicitHeight: 32; implicitWidth: 32; Layout.alignment: Qt.AlignTop; Layout.topMargin: -6; Layout.bottomMargin: -7; Layout.rightMargin: -11; leftPadding: 0; rightPadding: 0; Accessible.name: t("Close", "关闭"); onClicked: backend.edit("lan_moved", false) }
                                }
                                Flow {
                                    objectName: "lanMovedFirewall"; visible: Qt.platform.os === "windows" && !!s.form.lan_moved; Layout.fillWidth: true
                                    FText { text: t("Windows will ask for permission. Check \"Private networks\", then click \"Allow access\".", "Windows 会弹出确认框，"); color: theme.muted; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width) }
                                    FText { text: t("Check \"Private networks\", then click \"Allow access\".", "请勾选“专用网络”，再点“允许访问”。"); visible: uiLanguage.indexOf("zh") === 0; color: theme.muted; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width) }
                                }
                            }
                        }
                    }
                    FCard {
                        objectName: "installationCard"
                        Layout.fillWidth: true; padding: 22; spacing: 14
                        GridLayout {      // the key goes under the name where both do not fit in one row
                            readonly property bool stacked: placeName.implicitWidth + columnSpacing + placeKey.implicitWidth > parent.width      // of the card, see imagePackRow
                            Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 10; columns: stacked ? 1 : 2
                            FText { id: placeName; objectName: "installationName"; text: t("Install location", "安装位置"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                            FButton { id: placeKey; objectName: "shortcutButton"; text: ["created","present"].indexOf(s.shortcut.status) >= 0 ? t("Create desktop shortcut again", "重新创建桌面快捷方式") : t("Create desktop shortcut", "创建桌面快捷方式"); enabled: s.can_shortcut && !s.busy; onClicked: backend.action("shortcut", false) }
                        }
                        // The desktop icon could not be put there: one line below its key, never a failure of the page.
                        Rectangle {
                            id: shortcutHint; objectName: "shortcutHint"
                            readonly property string say: s.shortcut.say || ""
                            property string shown: ""   // the words stay while it fades out
                            onSayChanged: if (say) shown = say
                            Component.onCompleted: shown = say
                            opacity: say ? 1 : 0; visible: opacity > 0
                            Behavior on opacity { NumberAnimation { duration: 160 } }
                            Layout.fillWidth: true; implicitHeight: Math.max(theme.heightLg, shortcutHintRow.implicitHeight + 12)
                            radius: theme.radiusSm; color: theme.canvas
                            RowLayout {
                                id: shortcutHintRow
                                anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; leftMargin: 14; rightMargin: 6 }
                                spacing: 10
                                FIcon { kind: "info"; ink: theme.muted; implicitWidth: 16; implicitHeight: 16 }
                                FText {
                                    objectName: "shortcutHintText"; Layout.fillWidth: true; font.pixelSize: theme.micro + 1
                                    text: shortcutHint.shown === "folder" ? t("The desktop icon was not added. You can open FreeVideo from its install folder.", "桌面图标没有放上，可以从安装文件夹打开 FreeVideo。")
                                        : shortcutHint.shown === "blocked" ? t("Windows blocked the icon. Allow FreeVideo in Controlled folder access and retry.", "Windows 阻止了桌面图标。请在“受控文件夹访问”中允许 FreeVideo，然后重试。")
                                        : shortcutHint.shown === "again" ? t("The desktop icon was not added. Try again.", "桌面图标没有放上，请重试。")
                                        : t("The desktop icon was not added. You can open FreeVideo from the Start menu.", "桌面图标没有放上，可以从开始菜单打开 FreeVideo。")
                                }
                                FButton {
                                    objectName: "shortcutHintKey"; implicitHeight: 30; font.pixelSize: theme.micro + 1
                                    visible: shortcutHint.shown === "folder" || shortcutHint.shown === "blocked" && !s.shortcut.no_security
                                    text: shortcutHint.shown === "folder" ? t("Open folder", "打开文件夹") : t("Open Windows Security", "打开 Windows 安全中心")
                                    onClicked: shortcutHint.shown === "folder" ? backend.openShortcutTarget() : backend.openWindowsSecurity()
                                }
                                FButton { objectName: "shortcutHintClose"; text: "×"; flat: true; implicitHeight: 32; implicitWidth: 32; leftPadding: 0; rightPadding: 0; Accessible.name: t("Close", "关闭"); onClicked: backend.action("shortcut_seen", false) }
                            }
                        }
                        GridLayout {
                            visible: !!s.form.comfy || !!s.form.engine
                            Layout.fillWidth: true; columns: 2; columnSpacing: 0; rowSpacing: 10
                            // A row appears only when it has a value. Labels hold the icon's column, paths start under the status title.
                            FText { objectName: "homeComfyLabel"; visible: !!s.form.comfy; text: t("Creations and media", "作品和素材"); color: theme.muted; font.pixelSize: theme.micro + 1; Layout.preferredWidth: 84 }
                            FText { objectName: "homeComfy"; visible: !!s.form.comfy; text: s.form.comfy; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1 }
                            FText { visible: !!s.form.engine; text: "FreeVideo"; color: theme.muted; font.pixelSize: theme.micro + 1; Layout.preferredWidth: 84 }
                            FText { objectName: "homeEngine"; visible: !!s.form.engine; text: s.form.engine; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1 }
                        }
                        FText { objectName: "oldVersions"; visible: !!s.old_versions; text: "✓  " + s.old_versions; color: theme.success; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FText { objectName: "copiedModels"; visible: !!s.copied_models; text: s.copied_models || ""; color: theme.muted; font.pixelSize: theme.micro; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                        FText { objectName: "archivesDone"; visible: !!s.archives_toast; text: s.archives_toast || ""; color: theme.success; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FCheck { id: launchConsent; objectName: "launchConsent"; visible: s.needs_consent; text: s.consent; checked: accepted; enabled: !s.setup_job_wait; onToggled: accepted = checked; Layout.fillWidth: true }
                        FButton { objectName: "bundleLicensesButton"; visible: s.needs_consent; text: t("View licenses", "查看许可证"); flat: true; implicitHeight: theme.heightSm - 2; leftPadding: 32; font.pixelSize: theme.micro + 1; onClicked: licensesOpen = true }
                    }
                    FCard {
                        // Set up with MiniMax H3 Image alone: the video model is added through a reviewed installation.
                        objectName: "videoModelCard"; visible: !!s.video_missing
                        Layout.fillWidth: true; padding: 22; spacing: 10
                        RowLayout {
                            Layout.fillWidth: true; spacing: 14
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 4
                                FText { objectName: "videoModelTitle"; text: "MiniMax H3\u00a0Video"; font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText { objectName: "videoModelStatus"; text: t("Not installed", "未安装"); color: theme.muted; Layout.fillWidth: true }
                            }
                            FButton { objectName: "videoModelAdd"; text: t("Add", "添加"); enabled: !!s.can_add_video; onClicked: backend.action("add-video", false) }
                        }
                    }
                    FCard {
                        objectName: "imagePackCard"
                        visible: !!s.image_pack && s.image_pack.visible
                        Layout.fillWidth: true; padding: 22; spacing: 10
                        color: s.image_pack.install.state === "failed" ? theme.dangerSubtle : theme.surface
                        border.color: s.image_pack.install.state === "failed" ? theme.dangerLine : theme.border
                        GridLayout {
                            id: imagePackRow; objectName: "imagePackRow"
                            // The columns follow the card's own room, never this layout's width: the columns decide how wide its parts
                            // may be, so a layout that asks its own width asks what its answer changes, and at some widths it never
                            // ends (the window stays white and stops answering). Two columns only where the buttons leave the words room.
                            Layout.fillWidth: true; columnSpacing: 14; rowSpacing: 10
                            columns: parent.width < imagePackActions.rowWidth + columnSpacing + Math.max(imagePackTitle.implicitWidth, Math.min(260, imagePackState.lineWidth)) ? 1 : 2
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 4
                                FText { id: imagePackTitle; objectName: "imagePackTitle"; text: s.image_pack.title; font.weight: Font.DemiBold; Layout.fillWidth: true }
                                Flow {
                                    id: imagePackState
                                    // Its state and its size, one line; a long state wraps by itself and the size follows it.
                                    readonly property real lineWidth: (imagePackStatus.visible ? imagePackStatus.implicitWidth + imagePackDot.implicitWidth + 2 * spacing : 0) + imagePackSize.implicitWidth
                                    Layout.fillWidth: true; spacing: 5
                                    FText { id: imagePackStatus; objectName: "imagePackStatus"; visible: s.image_pack.install.state !== "failed"; text: s.image_pack.detail; color: theme.muted; width: Math.min(implicitWidth, imagePackState.width) }
                                    FText { id: imagePackDot; visible: imagePackStatus.visible; text: "·"; color: theme.muted }
                                    FText { id: imagePackSize; objectName: "imagePackSize"; text: gb(s.image_pack.total_bytes); color: theme.muted }
                                }
                                HoverHandler { id: imagePackWordsHover }
                            }
                            Flow {
                                id: imagePackActions
                                spacing: 14; Layout.fillWidth: parent.columns === 1; Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
                                // Beside the words one row at its natural width; under them only where both do not fit. Reckoned from the keys'
                                // words: a key's own width moves for a moment when its words go to the edge, and the columns must not follow that.
                                property real rowWidth: { var w = 0, n = 0; for (var i = 0; i < children.length; i++) if (children[i].visible) { w += Math.max(80, children[i].contentItem.implicitWidth + 32); n++ } return w + Math.max(0, n - 1) * spacing }
                                Layout.minimumWidth: parent.columns === 1 ? 0 : rowWidth
                                Layout.preferredWidth: parent.columns === 1 ? 0 : rowWidth
                                FButton { objectName: "imagePackInstall"; visible: !s.image_pack.ready && !(s.image_pack.repairable && s.image_pack.downloaded_bytes > 0) && !s.image_pack.busy; text: s.image_pack.downloaded_bytes > 0 ? t("Resume", "继续") : t("Download", "下载"); enabled: s.image_pack.can_act; onClicked: backend.imagePackAction("install") }
                                FButton { objectName: "imagePackCancel"; visible: s.image_pack.busy; text: t("Cancel", "取消"); flat: true; onClicked: backend.imagePackAction("cancel") }
                                FButton { id: imagePackRepair; objectName: "imagePackRepair"; visible: s.image_pack.repairable && s.image_pack.downloaded_bytes > 0 && !s.image_pack.busy; text: t("Repair", "修复"); enabled: s.image_pack.can_act; unavailable: s.image_pack.engine_state === "running"; onClicked: backend.imagePackAction("repair")
                                    HoverHandler { id: imagePackRepairHover }
                                    FToolTip { objectName: "imagePackRepairTip"; delay: 300; x: parent.width - width; y: parent.height + 4; visible: parent.unavailable && (imagePackRepairHover.hovered || s.image_pack.engine_clicked && parent.activeFocus) && !win.dialogShown
                                               text: t("FreeVideo is using the image model, so its files cannot be repaired or removed now. Choose \"Stop FreeVideo\" on the Launch page first.", "FreeVideo 正在使用图像模型，暂时不能修复或删除。请先在“启动”页点“停止 FreeVideo”。") }
                                }
                                FButton { id: imagePackCheck; objectName: "imagePackCheck"; visible: s.image_pack.ready && !s.image_pack.busy; text: t("Check files", "检查文件"); flat: true; flushLeft: imagePackRow.columns === 1 && !imagePackRepair.visible; flushRight: imagePackRow.columns === 2 && !imagePackRemove.visible; enabled: s.image_pack.can_act; unavailable: s.image_pack.engine_state === "running"; onClicked: backend.imagePackAction("verify")
                                    HoverHandler { id: imagePackCheckHover }
                                    FToolTip { objectName: "imagePackCheckTip"; delay: 300; x: parent.width - width; y: parent.height + 4; visible: parent.unavailable && (imagePackCheckHover.hovered || s.image_pack.engine_clicked && parent.activeFocus) && !win.dialogShown
                                               text: t("FreeVideo is using the image model, so its files cannot be checked or removed now. Choose \"Stop FreeVideo\" on the Launch page first.", "FreeVideo 正在使用图像模型，暂时不能检查文件或删除。请先在“启动”页点“停止 FreeVideo”。") }
                                }
                                FButton { id: imagePackRemove; objectName: "imagePackRemove"; visible: s.image_pack.removable_bytes > 0 && !s.image_pack.busy; text: t("Remove", "删除"); flat: true; flushLeft: imagePackRow.columns === 1 && !imagePackRepair.visible && !imagePackCheck.visible; flushRight: imagePackRow.columns === 2; enabled: s.image_pack.can_act; unavailable: s.image_pack.engine_state === "running"; onClicked: backend.imagePackAction("remove")
                                    HoverHandler { id: imagePackRemoveHover }
                                    FToolTip { objectName: "imagePackRemoveTip"; delay: 300; x: parent.width - width; y: parent.height + 4; visible: parent.unavailable && (imagePackRemoveHover.hovered || s.image_pack.engine_clicked && parent.activeFocus) && !win.dialogShown
                                               text: t("FreeVideo is using the image model, so its files cannot be checked or removed now. Choose \"Stop FreeVideo\" on the Launch page first.", "FreeVideo 正在使用图像模型，暂时不能检查文件或删除。请先在“启动”页点“停止 FreeVideo”。") }
                                }
                            }
                        }
                        // Why Repair, Check files and Remove are unavailable while FreeVideo runs is their hover tip, not a line on the card (12-18, 11-point check 3).
                        FText { objectName: "imagePackFailureReason"; visible: s.image_pack.install.state === "failed"; text: s.image_pack.detail; color: theme.danger; Layout.fillWidth: true }
                        Flow {
                            visible: s.image_pack.install.state === "failed" && !!s.image_pack.report_id
                            Layout.fillWidth: true; spacing: 8
                            FButton { objectName: "imagePackExport"; text: t("Export report", "导出报告"); enabled: s.report.status !== "running"; onClicked: startReportExport() }
                        }
                        FButton { objectName: "imagePackReport"; visible: s.image_pack.install.state === "failed" && s.image_pack.report_offered !== false; text: reportOpened((s.image_pack.detail || "") + (s.image_pack.report_line ? "\n" + s.image_pack.report_line : ""), t("Image pack", "图像模型包")) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened((s.image_pack.detail || "") + (s.image_pack.report_line ? "\n" + s.image_pack.report_line : ""), t("Image pack", "图像模型包")); onClicked: backend.reportProblem(plainText((s.image_pack.detail || "") + (s.image_pack.report_line ? "\n" + s.image_pack.report_line : "")), plainText(t("Image pack", "图像模型包"))) }
                        FMeter {
                            objectName: "imagePackProgress"; visible: s.image_pack.busy; Layout.fillWidth: true; active: visible
                            fraction: s.image_pack.install.total > 0 ? s.image_pack.install.done / s.image_pack.install.total : -1
                            // A download goes on after the window has closed; a repair, a check or a removal does not.
                            HoverHandler { id: imagePackMeterHover; margin: 10 }
                            FToolTip { objectName: "imagePackDownloadTip"; y: parent.height + 8; text: win.downloadGoesOn
                                       visible: parent.visible && s.image_pack.install.action === "install" && (imagePackWordsHover.hovered || imagePackMeterHover.hovered) && !win.dialogShown }
                        }
                    }
                    FCard {
                        // The model the Fast level needs, offered like the image models: the same words and button as
                        // Settings › Storage, so the page's "choose Switch model in the launcher" finds it here.
                        objectName: "fastModelCard"
                        visible: fastModelOffer
                        Layout.fillWidth: true; padding: 22; spacing: 10
                        GridLayout {
                            objectName: "fastModelRow"
                            Layout.fillWidth: true; columnSpacing: 14; rowSpacing: 10; columns: parent.width < 640 ? 1 : 2
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 4
                                FText { objectName: "fastModelTitle"; text: t("Video model", "视频模型"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText {
                                    objectName: "fastModelStatus"; color: theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                    // Offered: the top card's own words, which also say the old model is removed afterwards
                                    // (or kept for LoRAs), since this button starts that switch with no further question.
                                    text: upgrade.status === "available" ? upgradeExplanation()
                                          : t("A model that supports the Fast level: about {size} to download; on this GPU, the other levels are about 6–8% slower with it.",
                                              "支持极速档的模型：下载约 {size}；在这张显卡上，换用后其他档位约慢 6–8%。", {size: bytes(upgrade.download_bytes)})
                                }
                                // Too little disk: the model is still named and costed above, so this reads as a reason, not a
                                // failure, with how much is needed and where to free it.
                                FText {
                                    objectName: "fastModelDisk"; visible: upgrade.status === "low-disk"; color: theme.muted; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                    text: upgradeHeadline() + "\n" + upgradeExplanation()
                                }
                            }
                            FButton { objectName: "fastModelRoom"; visible: upgrade.status === "low-disk"; Layout.alignment: Qt.AlignRight | Qt.AlignVCenter; text: t("Clean up…", "清理…"); onClicked: showFiles() }
                            FButton {
                                objectName: "fastModelButton"; visible: upgrade.status === "available"
                                Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
                                text: t("Switch model", "更换模型")
                                enabled: s.can_manage && !upgrade.busy
                                onClicked: backend.upgradeModel()
                            }
                        }
                    }
                    FCard {
                        objectName: "promptModelCard"
                        visible: !!s.prompt_model && !s.prompt_model.ready && (s.prompt_model.suggest || s.prompt_model.busy || s.prompt_model.checking
                                 || ["failed", "cancelled"].indexOf(s.prompt_model.install.state) >= 0)
                        Layout.fillWidth: true; padding: 22; spacing: 10
                        GridLayout {
                            id: promptCardRow; objectName: "promptCardRow"
                            // One row as in the image model card; its columns follow the card's own room, for the reason given there.
                            Layout.fillWidth: true; columnSpacing: 14; rowSpacing: 10
                            columns: parent.width < promptCardActions.rowWidth + columnSpacing + 260 ? 1 : 2
                            FText {
                                objectName: "promptModelText"; Layout.fillWidth: true; wrapMode: Text.WordWrap
                                text: holdNames(win.promptModelLine())
                            }
                            Flow {
                                id: promptCardActions; objectName: "promptCardActions"
                                visible: !s.prompt_model.checking; spacing: 8
                                // Beside the words the line runs right to left: the main key ends where the key of the card above ends.
                                property real rowWidth: { var w = 0, n = 0; for (var i = 0; i < children.length; i++) if (children[i].visible) { w += children[i].implicitWidth; n++ } return w + Math.max(0, n - 1) * spacing }
                                layoutDirection: promptCardRow.columns === 1 ? Qt.LeftToRight : Qt.RightToLeft
                                Layout.fillWidth: promptCardRow.columns === 1; Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
                                Layout.minimumWidth: promptCardRow.columns === 1 ? 0 : rowWidth
                                Layout.preferredWidth: promptCardRow.columns === 1 ? 0 : rowWidth
                                FButton { objectName: "promptModelDownload"; visible: !s.prompt_model.busy && !s.prompt_model.checking
                                    // A download that stopped or failed carries on from where it was (the image pack row says it the same way); the
                                    // sentence above names this key, so the two always agree.
                                    text: s.prompt_model.install.state === "failed" || s.prompt_model.downloaded_bytes > 0 ? t("Resume", "继续") : t("Download", "下载")
                                    enabled: !s.busy; onClicked: backend.promptModelAction("install") }
                                FButton { objectName: "promptModelPause"; visible: s.prompt_model.busy; text: t("Cancel", "取消"); onClicked: backend.promptModelAction("cancel") }
                                FButton { objectName: "promptModelDismiss"; visible: s.prompt_model.suggest; text: t("Don't ask again", "不再提示"); flat: true; onClicked: backend.dismissPromptHint() }
                                FButton { objectName: "promptModelReport"; visible: s.prompt_model.install.state === "failed"; text: reportOpened(win.promptModelLine(), t("Prompt enhancer model", "提示词增强模型")) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(win.promptModelLine(), t("Prompt enhancer model", "提示词增强模型")); flat: true; onClicked: backend.reportProblem(plainText(win.promptModelLine()), plainText(t("Prompt enhancer model", "提示词增强模型"))) }
                            }
                        }
                        FMeter {
                            objectName: "promptModelProgress"; visible: s.prompt_model.busy; Layout.fillWidth: true; active: visible
                            fraction: s.prompt_model.install.total > 0 ? s.prompt_model.install.done / s.prompt_model.install.total : -1
                        }
                    }
                }

                Item { height: 18 }
            }
        }

        Rectangle {
            id: footer; objectName: "footer"; visible: win.pane === "page" && (!low || !!low.back)
            // Narrow: the reason has a line of its own over the keys.
            readonly property int reasonLine: win.narrow && narrowReason.visible ? narrowReason.implicitHeight + 10 : 0
            height: (win.narrow ? (narrowActions.twoRows ? 112 : s.setup_job_wait ? 84 : 64) : shortWindow ? 64 : 76) + reasonLine
            anchors.bottom: parent.bottom; width: parent.width; color: s.first_start ? "transparent" : theme.canvas
            Rectangle { height: 1; width: parent.width; color: theme.border }
            RowLayout {
                visible: !win.narrow
                anchors.fill: parent; anchors.leftMargin: 24; anchors.rightMargin: 24; spacing: 10
                FButton { objectName: win.narrow ? "" : "backButton"; text: t("Back", "上一步"); flat: true; visible: s.page === "models" || s.page === "progress" || (manualEnvironment && s.page === "comfy"); enabled: !s.busy; onClicked: backend.action("back", false) }
                Item { Layout.fillWidth: true }
                FText { objectName: win.narrow ? "" : "primaryReason"; visible: !!text && !noRetryCard && !low; text: primaryReason; color: theme.muted; font.pixelSize: theme.micro + 1
                        // It gives way to the keys: two lines where they leave little room.
                        Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: Math.ceil(implicitWidth); Layout.maximumWidth: Math.ceil(implicitWidth); horizontalAlignment: Text.AlignRight }
                FButton { visible: s.busy && !s.cleanup.busy && !s.stopping; text: t("Cancel", "取消"); onClicked: backend.action("stop", false) }
                FButton { objectName: win.narrow ? "" : "launchInstalledButton"; visible: updateFirst && s.retry_kind !== "launch"; flat: true; text: t("Launch current version", "启动当前版本"); onClicked: backend.action("primary", accepted) }
                FButton {
                    objectName: win.narrow ? "" : "primaryButton"; visible: !noRetryCard && !low; primary: !s.repair_offered && !(s.retry_kind === "launch" && engineUpdate.visible) && !manualFailure && !restoreAsked && !crowdedFolderCard && !deviceCheck; implicitWidth: Math.max(160, contentItem.implicitWidth+40); implicitHeight: theme.heightLg; waiting: !!s.setup_job_wait
                    text: s.setup_pending ? s.setup_wait_text : s.stopping ? t("Stopping…", "正在停止…") : s.busy ? t("Working…", "正在处理…") : primaryText()
                    enabled: !s.busy && !s.setup_pending && !needsRuntime && !s.location_problem && !noInternet
                    unavailable: consentMissing
                    onClicked: { if (consentMissing) { showConsent(); return } if (s.page === "comfy" && s.first_start && firstPickOffline) { offlineFromFirstPage(); return } if (s.retry_kind) { backend.action("retry", accepted); return } if (needsRuntime) { backend.browseRuntimePackage(); return } if (needsPackages) { backend.browsePackages(); return } if (updateFirst) { backend.update(""); return } backend.action(s.page === "launcher" && s.status === "open" ? "browser" : "primary", accepted) }
                }
            }
            FText {
                id: narrowReason; objectName: win.narrow ? "primaryReason" : ""
                visible: win.narrow && !!text && !noRetryCard && !low; text: primaryReason; color: theme.muted; font.pixelSize: theme.micro + 1
                anchors.top: parent.top; anchors.topMargin: 10; anchors.left: parent.left; anchors.right: parent.right; anchors.leftMargin: 12; anchors.rightMargin: 12
                horizontalAlignment: Text.AlignRight
            }
            Item {
                id: narrowActions
                visible: win.narrow
                anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; anchors.topMargin: footer.reasonLine
                // Reserve another row only when the optional launch action needs it.
                readonly property bool twoRows: launchInstalled.visible &&
                    (backButton.visible ? backButton.width + 8 : 0) +
                    (pauseButton.visible ? pauseButton.width + 8 : 0) +
                    launchInstalled.width + 8 + primaryButton.implicitWidth > width
                FButton {
                    id: backButton; objectName: win.narrow ? "backButton" : ""
                    anchors.left: parent.left; y: narrowActions.twoRows ? 10 : (parent.height - height) / 2
                    text: t("Back", "上一步"); flat: true; visible: s.page === "models" || s.page === "progress" || (manualEnvironment && s.page === "comfy"); enabled: !s.busy; onClicked: backend.action("back", false)
                }
                FButton {
                    id: pauseButton; anchors.left: backButton.visible ? backButton.right : parent.left; anchors.leftMargin: backButton.visible ? 8 : 0
                    y: (parent.height - height) / 2
                    visible: s.busy && !s.cleanup.busy && !s.stopping; text: t("Cancel", "取消"); onClicked: backend.action("stop", false)
                }
                // After a failed start, "Retry launch" already starts the installed version: one button, and the update banner leads.
                // Other retries (an import) start something else, so this one stays.
                FButton {
                    id: launchInstalled; objectName: win.narrow ? "launchInstalledButton" : ""
                    anchors.right: narrowActions.twoRows ? parent.right : primaryButton.left; anchors.rightMargin: narrowActions.twoRows ? 0 : 8
                    y: narrowActions.twoRows ? 10 : (parent.height - height) / 2
                    visible: updateFirst && s.retry_kind !== "launch"; flat: true; text: t("Launch current version", "启动当前版本"); onClicked: backend.action("primary", accepted)
                }
                FButton {
                    id: primaryButton; objectName: win.narrow ? "primaryButton" : ""; visible: !noRetryCard && !low
                    anchors.right: parent.right; y: narrowActions.twoRows ? parent.height - height - 10 : (parent.height - height) / 2
                    primary: !s.repair_offered && !(s.retry_kind === "launch" && engineUpdate.visible) && !manualFailure && !restoreAsked && !crowdedFolderCard && !deviceCheck
                    leftPadding: 12; rightPadding: 12
                    singleLine: !s.setup_job_wait; waiting: !!s.setup_job_wait
                    implicitWidth: Math.max(120, contentItem.implicitWidth + leftPadding + rightPadding); implicitHeight: s.setup_job_wait ? Math.max(theme.heightLg, contentItem.implicitHeight + 18) : theme.heightLg
                    width: Math.min(implicitWidth, Math.max(0, narrowActions.width - (narrowActions.twoRows ? 0 :
                        (backButton.visible ? backButton.width + 8 : 0) + (pauseButton.visible ? pauseButton.width + 8 : 0) +
                        (launchInstalled.visible ? launchInstalled.width + 8 : 0))))
                    text: s.setup_pending ? keepTogether(s.setup_wait_text) : s.stopping ? t("Stopping…", "正在停止…") : s.busy ? t("Working…", "正在处理…") : primaryText()
                    enabled: !s.busy && !s.setup_pending && !needsRuntime && !s.location_problem && !noInternet
                    unavailable: consentMissing
                    onClicked: { if (consentMissing) { showConsent(); return } if (s.page === "comfy" && s.first_start && firstPickOffline) { offlineFromFirstPage(); return } if (s.retry_kind) { backend.action("retry", accepted); return } if (needsRuntime) { backend.browseRuntimePackage(); return } if (needsPackages) { backend.browsePackages(); return } if (updateFirst) { backend.update(""); return } backend.action(s.page === "launcher" && s.status === "open" ? "browser" : "primary", accepted) }
                }
            }
        }
    }

    Item {
        // The terminal page is the terminal: its bar in the page's top row (left of the language key), the log under it.
        id: terminalPanel; objectName: "terminalPage"; visible: win.pane === "terminal"
        anchors.left: sidebar.right; anchors.right: parent.right; anchors.top: parent.top; anchors.bottom: parent.bottom
        RowLayout {
            objectName: "terminalBar"; spacing: 4
            // The keys' words start on the log's left edge (each key pads its word by 10).
            x: (win.narrow ? 12 : 24) - (logPick.visible ? 0 : 10); height: header.height
            width: headerTools.x - x - 16
            FComboBox {
                id: logPick; visible: s.logs.length > 1; model: s.logs; textRole: "label"; Layout.preferredWidth: 240; Layout.rightMargin: 8
                onActivated: backend.terminal(s.logs[currentIndex].path)
            }
            FButton { text: t("Copy log", "复制日志"); flat: true; implicitHeight: theme.heightSm; leftPadding: 10; rightPadding: 10; implicitWidth: contentItem.implicitWidth + 20; font.pixelSize: theme.micro + 1; enabled: !!s.log; onClicked: backend.copyLog() }
            FButton { text: t("Export report", "导出报告"); flat: true; implicitHeight: theme.heightSm; leftPadding: 10; rightPadding: 10; implicitWidth: contentItem.implicitWidth + 20; font.pixelSize: theme.micro + 1; enabled: s.report.status !== "running"; onClicked: startReportExport() }
            FButton { text: t("Clear", "清空"); flat: true; implicitHeight: theme.heightSm; leftPadding: 10; rightPadding: 10; implicitWidth: contentItem.implicitWidth + 20; font.pixelSize: theme.micro + 1; enabled: !!s.log; onClicked: backend.clearTerminal() }
            Item { Layout.fillWidth: true }
        }
        Rectangle {
            objectName: "terminalWell"
            anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.top: parent.top; anchors.topMargin: header.height
            color: theme.lite ? theme.surface : theme.bg
            Rectangle { width: parent.width; height: 1; color: theme.border }
            FText { anchors.centerIn: parent; visible: !s.log; text: t("Activity appears here after startup.", "启动后在此显示运行记录。"); color: theme.muted; font.pixelSize: theme.micro + 1 }
            ScrollView {
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar {}
                id: terminalScroll; anchors.fill: parent; anchors.leftMargin: win.narrow ? 12 : 24; anchors.topMargin: 16; anchors.bottomMargin: 12; anchors.rightMargin: 6
                visible: !!s.log; clip: true
                TextArea {
                    id: terminalText; objectName: "terminalText"; text: s.log || ""; textFormat: TextEdit.PlainText
                    readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap; leftPadding: 0; topPadding: 0; color: theme.text; font.family: theme.mono; font.pixelSize: 12; background: null
                    selectionColor: theme.accentDim
                    onTextChanged: if (!activeFocus) cursorPosition = length
                }
            }
        }
    }

    FPopup {
        id: adalnDialog; objectName: "adalnDialog"
        visible: s.adaln_dialog.remind && !settings.visible && !modelDialog.visible && !updateDialog.visible && !(s.archives_dialog && s.archives_dialog.remind) && !s.notice
        width: Math.min(480, win.width - 40); closePolicy: Popup.NoAutoClose
        contentItem: ColumnLayout {
            spacing: 14
            FText { objectName: "adalnDialogTitle"; text: s.adaln_dialog.title; font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
            FText { objectName: "adalnDialogText"; text: s.adaln_dialog.body; color: theme.muted; Layout.fillWidth: true }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                FButton { objectName: "adalnLaterButton"; text: s.adaln_dialog.later_text; flat: true; enabled: !s.adaln_dialog.busy; onClicked: backend.action("keep_adaln", false) }
                Item { Layout.fillWidth: true }
                FButton { objectName: "adalnDeleteButton"; text: s.adaln_dialog.delete_text; primary: true; enabled: !s.adaln_dialog.busy; onClicked: backend.action("delete_adaln", false) }
            }
        }
    }

    Loader {
        // The largest page, and not the one the window opens with: it is made once the window is there, a little at a time, and
        // at once when it is asked for. By its address: a type named here would be read before the window appears.
        id: accelPlace; objectName: "accelPlace"
        readonly property bool asked: win.pane === "accel"
        source: "AccelPage.qml"; active: false; asynchronous: true
        onAskedChanged: if (asked) { asynchronous = false; active = true }
        Timer { interval: 700; running: win.visible && !accelPlace.active; onTriggered: accelPlace.active = true }
        anchors.left: sidebar.right; anchors.right: parent.right; anchors.top: parent.top; anchors.bottom: parent.bottom
        anchors.topMargin: header.height
        Binding { target: accelPlace.item; when: accelPlace.item !== null; property: "visible"; value: accelPlace.asked && backend.accelShown }
        Binding { target: accelPlace.item; when: accelPlace.item !== null; property: "installed"; value: !!s.selected }
        Binding { target: accelPlace.item; when: accelPlace.item !== null; property: "idle"; value: !!s.selected && backend.accelShown && !s.busy }
        Connections {
            target: accelPlace.item
            function onInstallAsked() { pane = "page"; backend.action("setup", false) }
            function onMakersAsked(name) { licensesOf = accelPlace.item.makers; licensesAt = name; licensesOpen = true }
        }
    }
    AccelWait {     // its own file could not be read
        anchors.fill: accelPlace; visible: accelPlace.asked && backend.accelShown && accelPlace.status === Loader.Error
        failure: "PageFile"
        onAgain: { accelPlace.active = false; accelPlace.active = true }
    }

    Item {
        // The models page: what is installed, what can be, and one page per model.
        id: modelsPane; objectName: "modelsPane";   // not "modelsPage", the setup flow's models step
        visible: win.pane === "models"
        anchors.left: sidebar.right; anchors.right: parent.right; anchors.top: parent.top; anchors.bottom: parent.bottom
        anchors.topMargin: header.height
        property var installedList: []
        property var otherList: []
        readonly property bool looked: visible && win.visible && win.visibility !== Window.Minimized && !!s.selected      // not while the window is put away
        onLookedChanged: shelf.open(looked)
        function toFiles() { Qt.callLater(function() { modelsScroll.contentItem.contentY = Math.max(0, Math.min(modelFiles.y, modelsScroll.contentItem.contentHeight - modelsScroll.height)) }) }
        // How models are installed here (12-18): automatic (each model's Install), offline packages, or existing folders.
        property string method: "auto"
        Connections { target: win; function onInstalledKeysChanged() { modelsPane.installedList = win.installedKeys ? win.installedKeys.split(",") : [] }
                                   function onOtherKeysChanged() { modelsPane.otherList = win.otherKeys ? win.otherKeys.split(",") : [] } }
        Component.onCompleted: { installedList = win.installedKeys ? win.installedKeys.split(",") : []; otherList = win.otherKeys ? win.otherKeys.split(",") : [] }

        component ModelMark: Rectangle {
            id: mk
            required property var m
            property int size: 36
            implicitWidth: size; implicitHeight: size; radius: size >= 40 ? 10 : 8
            color: theme.raised; border.color: theme.border
            FIcon { anchors.centerIn: parent; width: Math.round(mk.size * 0.45); height: width; weight: 1.8; ink: theme.text
                    kind: mk.m ? (mk.m.group === "video" ? "cube" : mk.m.group === "image" ? "image" : "text") : "cube" }
        }
        component ModelChip: Rectangle {
            property string word: ""
            implicitWidth: chipWord.implicitWidth + 12; implicitHeight: 18; radius: 4
            color: "transparent"; border.color: theme.border
            FText { id: chipWord; anchors.centerIn: parent; text: parent.word; font.pixelSize: 11; color: theme.muted; lineHeight: 1 }
        }
        // A row in a group card (81 px). The key, and on a download its time left and bar, sit before the chevron.
        component ModelRowItem: Item {
            id: rg
            required property string key
            required property int index
            readonly property var m: win.modelRow(key) || ({key: key, name: "", group: "image", state: "missing", bytes: 0, done: 0, left: 0, rate: 0})
            readonly property bool confirming: win.modelConfirm === "cancel:" + key
            readonly property bool busy: m.state === "downloading" || m.state === "removing" || m.state === "checking"
            objectName: "modelRow-" + key
            Layout.fillWidth: true; implicitHeight: 81
            opacity: 0
            NumberAnimation on opacity { from: 0; to: 1; duration: 300; easing.type: Easing.OutCubic }
            FDivider { visible: rg.index > 0; width: parent.width }
            Rectangle { x: -8; y: 2; width: parent.width + 16; height: parent.height - 4; radius: theme.radiusMd
                        color: rowHover.containsMouse ? theme.hover : "transparent" }
            MouseArea { id: rowHover; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: { win.modelConfirm = ""; win.modelOpen = rg.key } }
            RowLayout {
                x: 0; y: 0; width: parent.width; height: 81; spacing: 14
                ModelMark { m: rg.m; size: 36 }
                ColumnLayout {
                    Layout.fillWidth: true; Layout.minimumWidth: 120; spacing: 5
                    RowLayout { spacing: 8; Layout.fillWidth: true
                        FText { text: rg.m.name; font.pixelSize: 15; font.weight: Font.DemiBold; wrapMode: Text.NoWrap; lineHeight: 1; Layout.preferredHeight: 20; verticalAlignment: Text.AlignVCenter }
                        ModelChip { word: win.kindWord(rg.m) }
                        Item { Layout.fillWidth: true } }
                    FText { visible: text !== ""; font.family: theme.mono; font.pixelSize: theme.micro; color: theme.muted; wrapMode: Text.NoWrap; text: win.modelSize(rg.m) }
                }
                ColumnLayout {
                    // Downloading: time left and the percentage over one bar, just left of the key.
                    visible: rg.busy && !rg.confirming
                    Layout.preferredWidth: 168; Layout.maximumWidth: 168; Layout.minimumWidth: 168; spacing: 6
                    RowLayout { Layout.fillWidth: true
                        FText { text: rg.m.state === "downloading" ? win.modelEta(rg.m) : rg.m.state === "removing" ? t("Removing", "正在删除") : t("Checking", "正在检查")
                                font.pixelSize: theme.micro; font.weight: Font.Medium; color: theme.accent }
                        Item { Layout.fillWidth: true }
                        FText { visible: rg.m.state === "downloading"; text: win.modelPct(rg.m) + "%"; font.pixelSize: theme.micro; color: theme.muted; font.features: { "tnum": 1 } } }
                    FMeter { Layout.fillWidth: true; active: true; fraction: rg.m.state === "downloading" ? Math.min(1, rg.m.done / Math.max(1, rg.m.bytes)) : -1 }
                }
                FText { visible: rg.confirming; objectName: "modelCancelAsk"; font.weight: Font.Normal; Layout.maximumWidth: 280; wrapMode: Text.WordWrap; font.pixelSize: theme.micro; color: theme.muted
                        text: t("The {size} downloaded will be kept.", "已下载的 {size} 会保留。", {size: gb(rg.m.done)}) }
                FButton { visible: rg.confirming; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredHeight: 32; implicitWidth: Math.max(72, contentItem.implicitWidth + 16)
                          text: t("Cancel download", "取消下载"); onClicked: { win.modelConfirm = ""; backend.modelAction(rg.key, "cancel") } }
                FButton { visible: rg.confirming; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredHeight: 32; implicitWidth: Math.max(72, contentItem.implicitWidth + 16)
                          text: t("Keep downloading", "继续下载"); onClicked: win.modelConfirm = "" }
                FButton { visible: (rg.m.state === "downloading") && !rg.confirming; objectName: "modelCancel-" + rg.key; singleLine: true; font.weight: Font.Normal
                          leftPadding: 8; rightPadding: 8; Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                          text: t("Cancel", "取消"); onClicked: win.modelConfirm = "cancel:" + rg.key }
                FText { visible: rg.m.waiting === true; objectName: "modelWaits-" + rg.key; font.pixelSize: theme.micro; color: theme.muted; wrapMode: Text.NoWrap; text: t("Queued", "排队中") }
                FButton { visible: rg.m.waiting === true; objectName: "modelUnqueue-" + rg.key; singleLine: true; font.weight: Font.Normal
                          leftPadding: 8; rightPadding: 8; Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                          text: t("Cancel", "取消"); onClicked: backend.modelAction(rg.key, "cancel") }
                FButton { visible: (rg.m.state === "missing" || rg.m.state === "paused") && rg.m.waiting !== true; objectName: "modelInstall-" + rg.key
                          outline: true; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                          text: rg.m.state === "paused" ? t("Resume", "继续") : t("Install", "安装")
                          // The video model of an installation set up with the environment alone: its size comes from the plan.
                          enabled: rg.m.can_act !== false && (rg.m.bytes > 0 || rg.key === "video" || rg.m.state === "paused")
                          onClicked: { var queues = rg.m.queues === true; backend.modelAction(rg.key, "install"); if (rg.key === "video" && !queues) win.pane = "page" } }
                FIcon { kind: "chevron-down"; rotation: -90; Layout.preferredWidth: 16; Layout.preferredHeight: 16; weight: 2
                        ink: rowHover.containsMouse ? theme.text : theme.muted }
            }
        }

        Rectangle {
            // What has just gone, for a moment.
            id: goneNote
            property string words: ""
            parent: modelsPane; anchors.horizontalCenter: parent.horizontalCenter; anchors.bottom: parent.bottom; anchors.bottomMargin: 24; z: 5
            opacity: 0; visible: opacity > 0; width: Math.min(goneWords.implicitWidth + 36, win.paneColumn); height: goneWords.implicitHeight + 18; radius: 20
            color: theme.raised; border.color: theme.border
            Behavior on opacity { NumberAnimation { duration: 200 } }
            Timer { id: goneClock; interval: 4000; onTriggered: goneNote.opacity = 0 }
            Connections { target: shelf; function onGone(row) { if (!modelsPane.visible) return; goneNote.words = modelFiles.goneWords(row); goneNote.opacity = 1; goneClock.restart() } }
            Accessible.role: Accessible.AlertMessage; Accessible.name: words
            FText { id: goneWords; objectName: "modelFilesGone"; text: goneNote.words; anchors.centerIn: parent; width: Math.min(implicitWidth, parent.width - 36); horizontalAlignment: Text.AlignHCenter }
        }
        // The list.
        ColumnLayout {
            visible: win.modelOpen === ""
            x: (parent.width - win.paneColumn) / 2; width: win.paneColumn + modelsScroll.ScrollBar.vertical.width; height: parent.height; spacing: 20
            Item { Layout.preferredHeight: 16 }
            FText { objectName: "modelsTitle"; Layout.rightMargin: modelsScroll.ScrollBar.vertical.width; text: t("Models", "模型"); horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true
                    font.pixelSize: win.compact ? 26 : theme.hero; font.weight: Font.DemiBold }
            // Why an Install key below is grey: what is running now.
            FText { objectName: "modelsReason"; visible: !!text && (modelKeyHeld || modelsPane.method !== "auto" && !s.can_manage); text: s.models_reason || ""
                    Layout.rightMargin: modelsScroll.ScrollBar.vertical.width; color: theme.muted; horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true }
            ScrollView {
                id: modelsScroll
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar { policy: ScrollBar.AlwaysOff }
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.bottomMargin: 8; contentWidth: availableWidth; clip: true
                ColumnLayout {
                    width: modelsScroll.availableWidth - modelsScroll.ScrollBar.vertical.width; spacing: 24
                    // The three ways of the setup's model step, in the first page's cards: automatic install (each model's
                    // Install below), offline packages (import, then check), existing model folders (add, then check).
                    ColumnLayout {
                        objectName: "modelsMethods"; visible: !!s.selected && !s.portable; Layout.fillWidth: true; spacing: 12
                        FChoiceRow {
                            objectName: "modelsMethodChoice"; across: 3; Layout.fillWidth: true
                            FChoice { objectName: "modelsAutoMethod"; glass: true; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                                      text: t("Automatic install", "自动安装"); detail: t("Downloads every model.", "联网下载所需的全部模型。")
                                      checked: modelsPane.method === "auto"; enabled: !s.busy; onClicked: modelsPane.method = "auto" }
                            FChoice { objectName: "modelsOfflineMethod"; glass: true; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                                      text: t("Offline install", "离线包安装"); detail: t("Download, then import.", "从夸克或网页下载后导入。")
                                      checked: modelsPane.method === "offline"; enabled: !s.busy; onClicked: modelsPane.method = "offline" }
                            FChoice { objectName: "modelsFolderMethod"; glass: true; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                                      text: t("Use existing models", "使用已有模型文件夹"); detail: t("Uses models you already have.", "自动匹配子文件夹中的模型，只补齐缺少的文件。")
                                      checked: modelsPane.method === "folders"; enabled: !s.busy
                                      onClicked: { modelsPane.method = "folders"; if (!reuseSelected) backend.browse("model_dirs") } }
                        }
                        FCard {
                            objectName: "modelsOfflineCard"; visible: modelsPane.method === "offline"; reveal: true; Layout.fillWidth: true; padding: 20; spacing: 14
                            GridLayout {
                                Layout.fillWidth: true; columns: win.compact ? 1 : 2; columnSpacing: 24; rowSpacing: 18
                                ColumnLayout {
                                    Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop; spacing: 10
                                    FText { text: t("1. Download your packages", "1. 下载离线包"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                    Repeater {
                                        model: cloudLinks
                                        // Which packages to take: in the key's hover, not as a resident paragraph (12-18).
                                        delegate: FButton { id: quarkKey; required property var modelData; required property int index; objectName: "modelsOfflineShare-" + index; text: t("Download model packs from Quark ↗", "从夸克下载模型包 ↗"); Layout.maximumWidth: parent.width; onClicked: backend.link(modelData.url)
                                                            FToolTip { objectName: "modelsOfflineGuide"; text: holdNames(s.offline.guide); delay: 300; visible: quarkKey.hovered && !!s.offline.guide && !win.dialogShown } }
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop; spacing: 10
                                    FText { text: t("2. Import when downloaded", "2. 下载完成后导入"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                    Rectangle {
                                        Layout.fillWidth: true; implicitHeight: Math.max(130, modelsDropContents.implicitHeight + 32); radius: theme.radiusMd
                                        color: modelsDrop.containsDrag ? theme.accentSubtle : theme.bg
                                        border.color: modelsDrop.containsDrag ? theme.accent : theme.sheen; border.width: modelsDrop.containsDrag ? 2 : 1
                                        DropArea {
                                            id: modelsDrop; objectName: "modelsPackageDrop"; anchors.fill: parent; enabled: !s.busy
                                            onDropped: function(drop) { if (drop.hasUrls) { backend.importPackages(drop.urls); drop.acceptProposedAction() } }
                                        }
                                        ColumnLayout {
                                            id: modelsDropContents; anchors.centerIn: parent; width: parent.width - 28; spacing: 10
                                            FIcon { kind: "download"; ink: modelsDrop.containsDrag ? theme.accent : theme.muted; Layout.alignment: Qt.AlignHCenter; Layout.preferredWidth: 22; Layout.preferredHeight: 22 }
                                            FText { text: t("Drop model ZIPs here — no extraction needed", "将模型 ZIP 拖到这里，无需解压"); Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; font.pixelSize: theme.micro; color: theme.muted }
                                            FButton { objectName: "modelsImportPackages"; text: t("Choose model packages…", "选择模型包…"); enabled: !s.busy; Layout.alignment: Qt.AlignHCenter; Layout.maximumWidth: parent.width; implicitHeight: theme.height; onClicked: backend.browsePackages() }
                                        }
                                    }
                                }
                            }
                            // What was dropped and is no package, and an import that failed: the Installation page has them over its own cards.
                            FText { id: modelsImportNotice; objectName: "modelsImportNotice"; visible: !!text; onTextChanged: bringSoon.restart(); color: theme.muted; font.pixelSize: theme.micro + 1; Layout.fillWidth: true
                                    text: importNotice }
                            FText { id: modelsImportFailure; objectName: "modelsImportFailure"; visible: s.offline.status === "error" && !!s.error; onTextChanged: bringSoon.restart(); color: theme.danger; font.pixelSize: theme.micro + 1; Layout.fillWidth: true
                                    text: visible ? [s.failure.kind === "unknown" ? t("The offline package was not imported", "离线包未能导入") : s.failure.title || "", win.failureText].filter(function(line) { return line.trim() }).join("\n") : "" }
                            FMeter { visible: ["running", "preparing"].indexOf(s.offline.status) >= 0; Layout.fillWidth: true; fraction: win.fraction(s.offline); active: visible }
                            FText { id: modelsImportLine; objectName: "modelsImportLine"; onVisibleChanged: if (visible) bringSoon.restart(); visible: !!s.offline.detail; text: s.offline.detail + (number(s.offline.total) ? " · " + bytes(s.offline.done) + " / " + bytes(s.offline.total) : ""); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            ImportedPackages { objectName: "modelsPaneImported"; Layout.fillWidth: true }
                        }
                        FCard {
                            objectName: "modelsFolderCard"; visible: modelsPane.method === "folders"; reveal: true; Layout.fillWidth: true; padding: 20; spacing: 10
                            RowLayout {
                                Layout.fillWidth: true; spacing: 12
                                FText { text: t("Add the folder that holds your models.", "添加存放模型的总目录。"); color: theme.muted; Layout.fillWidth: true }
                                FButton { objectName: "modelsAddFolder"; text: t("Add folder", "添加目录"); enabled: s.can_manage; onClicked: backend.browse("model_dirs") }
                            }
                            Repeater {
                                model: s.own_model_folders
                                delegate: Rectangle {
                                    required property string modelData; required property int index
                                    objectName: "modelsFolderRow-" + index
                                    Layout.fillWidth: true; implicitHeight: s.model_folders_away.length ? (win.narrow ? 72 : 56) : 42; radius: theme.radiusSm; color: theme.bg
                                    RowLayout {
                                        anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 4; spacing: 10
                                        FIcon { kind: "folder"; ink: theme.muted; Layout.preferredWidth: 16; Layout.preferredHeight: 16 }
                                        ColumnLayout {
                                            Layout.fillWidth: true; spacing: 0
                                            FText { text: modelData; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1 }
                                            FText { objectName: "modelsFolderAway-" + index; visible: s.model_folders_away.indexOf(modelData) >= 0; text: t("The disk is not connected", "这块硬盘没有连接"); color: theme.warning; font.pixelSize: theme.micro; Layout.fillWidth: true; wrapMode: Text.WordWrap; elide: Text.ElideRight; maximumLineCount: 2 }
                                        }
                                        FButton { objectName: "modelsRemoveFolder-" + index; text: t("Remove", "移除"); flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro; enabled: !s.busy; onClicked: backend.removeFolder(s.form.model_dirs.indexOf(modelData)) }
                                    }
                                }
                            }
                        }
                        // Offline packages and folders are checked as the model step checks them; the plan is reviewed before anything downloads.
                        RowLayout {
                            visible: modelsPane.method !== "auto"; Layout.fillWidth: true; spacing: 12
                            Item { Layout.fillWidth: true }
                            FText { objectName: "modelsCheckReason"; visible: s.can_manage && !s.busy && !modelsCheckKey.enabled; color: theme.muted; font.pixelSize: theme.micro + 1
                                    text: modelsPane.method === "folders" ? t("Add a model folder first.", "请先添加模型目录。") : t("Choose model packages first.", "请先选择模型包。") }
                            FButton { id: modelsCheckKey; objectName: "modelsCheckInstall"; primary: true; text: t("Check & continue", "检查并继续")
                                      enabled: s.can_manage && !s.busy && (modelsPane.method === "folders" ? reuseSelected : s.offline.models > 0 || s.form.model_dirs.length > 0)
                                      onClicked: { backend.action("install-models", false); win.pane = "page" } }
                        }
                    }
                    ModelFiles {
                        id: modelFiles
                        objectName: "modelFiles"; visible: !!s.selected && !shelf.view.failed; Layout.fillWidth: true
                        view: shelf.view; onAct: function(id, action) { shelf.act(id, action) }
                    }
                    ModelFiles {
                        objectName: "otherFiles"; others: true; visible: modelFiles.visible && rows.length > 0; Layout.fillWidth: true
                        view: shelf.view; onAct: function(id, action) { shelf.act(id, action) }
                    }
                    FGroup {
                        // Only where the disk could not be read: what is installed is still said.
                        objectName: "modelsInstalled"; fill: theme.surface; gap: 0; headGap: 3; visible: shelf.view.failed === true && modelsPane.installedList.length > 0; Layout.fillWidth: true; title: t("Installed", "已安装")
                        Repeater { model: modelsPane.installedList; delegate: ModelRowItem { required property var modelData; key: modelData } }
                    }
                    FGroup {
                        objectName: "modelsMore"; fill: theme.surface; gap: 0; headGap: 3; visible: modelsPane.otherList.length > 0; Layout.fillWidth: true; title: t("Not installed", "未安装")
                        Repeater { model: modelsPane.otherList; delegate: ModelRowItem { required property var modelData; key: modelData } }
                    }
                }
            }
        }

        // One model.
        ColumnLayout {
            id: modelPage; objectName: "modelDetail"
            visible: win.modelOpen !== ""
            readonly property var m: win.modelRow(win.modelOpen)
            readonly property bool askRemove: win.modelConfirm === "remove:" + win.modelOpen
            property var preview: ({})
            onAskRemoveChanged: preview = askRemove ? backend.modelRemovePreview(win.modelOpen) : ({})
            x: (parent.width - win.paneColumn) / 2; width: win.paneColumn; height: parent.height; spacing: 20
            Item { Layout.preferredHeight: 0 }
            AbstractButton {
                id: backRow; objectName: "modelBack"; Layout.preferredHeight: 32; Layout.topMargin: -4; Layout.leftMargin: -4; implicitWidth: backWords.implicitWidth + 24
                hoverEnabled: true; onClicked: { win.modelConfirm = ""; win.modelOpen = "" }
                contentItem: Row { spacing: 8
                    FIcon { kind: "chevron-down"; rotation: 90; width: 16; height: 16; weight: 2; ink: backRow.hovered ? theme.text : theme.muted; anchors.verticalCenter: parent.verticalCenter }
                    FText { id: backWords; text: t("Models", "模型"); color: backRow.hovered ? theme.text : theme.muted; font.weight: Font.Medium; anchors.verticalCenter: parent.verticalCenter } }
                background: Item {}
            }
            RowLayout {
                Layout.topMargin: 16; spacing: 20
                ModelMark { m: modelPage.m; size: 64 }
                FText { text: modelPage.m ? modelPage.m.name : ""; font.pixelSize: 26; font.weight: Font.DemiBold; lineHeight: 1; Layout.rightMargin: -8 }
                ModelChip { word: modelPage.m ? win.kindWord(modelPage.m) : "" }
                Item { Layout.fillWidth: true }
                Rectangle {
                    objectName: "modelStateTag"; visible: !!modelPage.m && modelPage.m.state !== "downloading"
                    implicitWidth: tagRow.implicitWidth + 22; implicitHeight: 24; radius: 12
                    readonly property color tone: modelPage.m && modelPage.m.state === "installed" ? theme.success : theme.muted
                    color: Qt.alpha(tone, 0.13); border.color: Qt.alpha(tone, 0.28)
                    Row { id: tagRow; anchors.centerIn: parent; spacing: 6
                        Rectangle { width: 6; height: 6; radius: 3; color: parent.parent.tone; anchors.verticalCenter: parent.verticalCenter }
                        FText { font.pixelSize: theme.micro; font.weight: Font.Medium; color: parent.parent.tone; lineHeight: 1
                                text: !modelPage.m ? "" : modelPage.m.state === "installed" ? t("Installed", "已安装")
                                      : modelPage.m.state === "paused" ? t("Paused", "已暂停") : modelPage.m.state === "removing" ? t("Removing", "正在删除") : t("Not installed", "未安装") } }
                }
                FButton { objectName: "modelCancelTop"; visible: !!modelPage.m && modelPage.m.state === "downloading"; singleLine: true; leftPadding: 8; rightPadding: 8; font.weight: Font.Normal
                          Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32; text: t("Cancel", "取消")
                          onClicked: win.modelConfirm = "cancel:" + win.modelOpen }
            }
            FGroup {
                // Downloading: state and sizes left, speed, time and percent right, one bar; then a row per component.
                objectName: "modelProgress"; fill: theme.surface; padX: 20; padY: 16; gap: 8
                visible: !!modelPage.m && modelPage.m.state === "downloading"; Layout.fillWidth: true; Layout.topMargin: 13
                RowLayout { Layout.fillWidth: true; spacing: 12
                    HoverHandler { id: modelWordsHover }
                    FText { text: t("Downloading", "下载中"); font.weight: Font.Medium; color: theme.accent }
                    FText { text: modelPage.m ? gb(modelPage.m.done) + " / " + gb(modelPage.m.bytes) : ""; font.weight: Font.Normal }
                    Item { Layout.fillWidth: true }
                    FText { visible: !!modelPage.m && modelPage.m.rate > 0; font.pixelSize: theme.micro; color: theme.muted; font.weight: Font.Normal
                            text: modelPage.m ? gb(modelPage.m.rate) + "/s" + (modelPage.m.left > 0 ? " · " + win.modelEta(modelPage.m) : "") : "" }
                    FText { text: modelPage.m ? win.modelPct(modelPage.m) + "%" : ""; font.weight: Font.Normal; font.features: { "tnum": 1 } } }
                FMeter { Layout.fillWidth: true; active: true; fraction: modelPage.m && modelPage.m.bytes > 0 ? Math.min(1, modelPage.m.done / modelPage.m.bytes) : -1
                    HoverHandler { id: modelMeterHover; margin: 10 }
                    FToolTip { objectName: "modelDownloadTip"; y: parent.height + 8; text: win.downloadGoesOn
                               visible: parent.visible && (modelWordsHover.hovered || modelMeterHover.hovered) && !win.dialogShown } }
                RowLayout {
                    visible: win.modelConfirm === "cancel:" + win.modelOpen; objectName: "modelCancelAsk"; Layout.fillWidth: true; Layout.topMargin: 4; spacing: 12
                    FText { Layout.fillWidth: true; wrapMode: Text.WordWrap; color: theme.muted; font.weight: Font.Normal
                            text: t("The {size} downloaded will be kept.", "已下载的 {size} 会保留。", {size: modelPage.m ? gb(modelPage.m.done) : ""}) }
                    FButton { singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredHeight: 32; implicitWidth: Math.max(72, contentItem.implicitWidth + 16)
                              text: t("Cancel download", "取消下载"); onClicked: { win.modelConfirm = ""; backend.modelAction(win.modelOpen, "cancel") } }
                    FButton { singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredHeight: 32; implicitWidth: Math.max(72, contentItem.implicitWidth + 16)
                              text: t("Keep downloading", "继续下载"); onClicked: win.modelConfirm = "" } }
                Repeater {
                    model: modelPage.m && modelPage.m.parts ? modelPage.m.parts : []
                    delegate: Item {
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true; implicitHeight: index === 0 ? 53 : 52
                        Layout.topMargin: index === 0 ? 4 : 0
                        Layout.bottomMargin: index < (modelPage.m && modelPage.m.parts ? modelPage.m.parts.length : 0) - 1 ? -8 : -17
                        FDivider { width: parent.width; visible: true }
                        RowLayout {
                            y: 1; width: parent.width; height: 52; spacing: 20
                            FText { text: modelData.name; Layout.fillWidth: true; font.weight: Font.Medium }
                            FText { text: modelData.state === "active" ? gb(modelData.done) + " / " + gb(modelData.bytes) : gb(modelData.bytes); horizontalAlignment: Text.AlignRight
                                    font.pixelSize: theme.micro; font.weight: Font.Normal; color: theme.muted }
                            FMeter { Layout.preferredWidth: 120; active: modelData.state === "active"
                                     fraction: modelData.state === "checking" ? -1 : modelData.bytes > 0 ? Math.min(1, modelData.done / modelData.bytes) : 0 }
                            FText { Layout.preferredWidth: 88; horizontalAlignment: Text.AlignRight; font.features: { "tnum": 1 }
                                    font.pixelSize: modelData.state === "active" ? theme.micro : 13; font.weight: modelData.state === "active" || modelData.state === "checking" ? Font.Medium : Font.Normal
                                    color: modelData.state === "checking" || modelData.state === "active" ? theme.accent : theme.muted
                                    text: modelData.state === "checking" ? t("Checking", "校验中") : modelData.state === "queued" ? t("Queued", "排队中")
                                          : modelData.state === "done" ? t("Done", "完成") : Math.floor(100 * modelData.done / Math.max(1, modelData.bytes)) + "%" } }
                    }
                }
            }
            FGroup {
                objectName: "modelFacts"; fill: theme.surface; padX: 20; padY: 10; Layout.fillWidth: true; Layout.topMargin: 16
                RowLayout { Layout.fillWidth: true; spacing: 16
                    FText { text: t("Install location", "安装位置"); font.weight: Font.Normal; color: theme.muted; Layout.alignment: Qt.AlignVCenter; Layout.preferredHeight: 32; verticalAlignment: Text.AlignVCenter }
                    FText { Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.alignment: Qt.AlignVCenter; Layout.preferredHeight: 32; verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight; elide: Text.ElideMiddle; font.weight: Font.Normal; text: modelPage.m ? modelPage.m.place || "" : "" }
                    FButton { text: t("Show in folder", "在文件夹中显示"); flat: true; singleLine: true; font.weight: Font.Normal; font.pixelSize: 13; leftPadding: 0; rightPadding: 0; implicitWidth: contentItem.implicitWidth; Layout.minimumWidth: contentItem.implicitWidth; Layout.fillWidth: false; Layout.preferredHeight: 32
                              onClicked: backend.openModelFolder(modelPage.m ? modelPage.m.place || "" : "") } }
                RowLayout { objectName: "modelDiskRow"; visible: win.modelDisk(modelPage.m) !== ""; Layout.fillWidth: true; spacing: 16
                    FText { text: t("Disk space", "占用空间"); font.weight: Font.Normal; color: theme.muted; Layout.alignment: Qt.AlignVCenter; Layout.preferredHeight: 32; verticalAlignment: Text.AlignVCenter }
                    FText { objectName: "modelDiskText"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.alignment: Qt.AlignVCenter; Layout.preferredHeight: 32; verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight; font.weight: Font.Normal; text: win.modelDisk(modelPage.m) } }
            }
            ColumnLayout {
                // Installed and removable: one danger key; its question and what it frees come first, on its own line.
                visible: !!modelPage.m && modelPage.m.removable; Layout.fillWidth: true; Layout.topMargin: -4; spacing: 12
                FText { visible: modelPage.askRemove; objectName: "modelRemoveAsk"; font.weight: Font.Normal; Layout.fillWidth: true; wrapMode: Text.WordWrap; horizontalAlignment: Text.AlignRight; color: theme.muted
                        text: (modelPage.preview.replacement ? t("This frees {size}; you will need to download it again to use it. Image view will use {name}.", "将释放 {size}，以后使用需要重新下载。图像视图将改用 {name}。", {size: gb(modelPage.preview.bytes || 0), name: modelPage.preview.replacement})
                                                             : t("This frees {size}; you will need to download it again to use it.", "将释放 {size}，以后使用需要重新下载。", {size: gb(modelPage.preview.bytes || 0)})) }
                RowLayout { Layout.fillWidth: true; spacing: 12
                    Item { Layout.fillWidth: true }
                    FButton { visible: modelPage.askRemove; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredHeight: 32; text: t("Keep", "保留"); onClicked: win.modelConfirm = "" }
                    FButton { objectName: "modelRemove"; danger: true; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredHeight: 32; implicitWidth: Math.max(84, contentItem.implicitWidth + 16)
                              font.weight: Font.Normal; font.pixelSize: 13; enabled: !modelPage.m || modelPage.m.can_act !== false
                              text: modelPage.askRemove ? t("Delete now", "确认删除") : t("Delete model", "删除模型")
                              onClicked: { if (modelPage.askRemove) { win.modelConfirm = ""; win.modelOpen = ""; backend.modelAction(modelPage.m.key, "remove") } else win.modelConfirm = "remove:" + win.modelOpen } }
                }
            }

            Item { Layout.fillHeight: true }
        }
    }

    Item {
        // The settings page, right of the side bar in the page column.
        id: settings; objectName: "settingsDialog"; visible: win.pane === "settings"
        anchors.left: sidebar.right; anchors.right: parent.right; anchors.top: parent.top; anchors.bottom: parent.bottom
        anchors.topMargin: header.height
        // Leaving Settings leaves its sets of choices: a keyboard choice still waiting is picked first, as leaving with Tab.
        onVisibleChanged: if (!visible) { proxyModeChoice.flush(); sourceChoiceGroup.flush() }
        ColumnLayout {
            // One scroll bar width wider on the right: the cards keep the page column, the bar sits just outside it.
            x: (parent.width - win.paneColumn) / 2; width: win.paneColumn + settingsScroll.ScrollBar.vertical.width; height: parent.height; spacing: 20
            Item { Layout.preferredHeight: 16 }
            FText { objectName: "settingsHeading"; Layout.rightMargin: settingsScroll.ScrollBar.vertical.width; text: t("Settings", "设置"); horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true
                    font.pixelSize: win.compact ? 26 : theme.hero; font.weight: Font.DemiBold }
            Item {
                // Page tabs as the toolbar of a macOS settings window: icon over name, the current one on a light ground.
                objectName: "settingsTabs"; Layout.fillWidth: true; Layout.rightMargin: settingsScroll.ScrollBar.vertical.width
                implicitHeight: 45      // 8 px between the current tab's ground and the line
                Row {
                    id: settingsTabRow
                    // Side space of a name: less where the three would reach past the column (French in the narrowest window).
                    readonly property int side: {
                        var all = 2 * spacing
                        for (var i = 0; i < settingsTabRepeater.count; i++) { var one = settingsTabRepeater.itemAt(i); all += one ? Math.max(76, one.nameWidth + 28) : 76 }
                        return all > parent.width ? 7 : 14
                    }
                    // Pulled up under the heading so the cards start near where A starts and the last card stays whole.
                    anchors.horizontalCenter: parent.horizontalCenter; y: -12; spacing: 6
                    Repeater {
                        id: settingsTabRepeater
                        model: [{value: "downloads", label: t("Downloads", "下载"), icon: "download"},
                                {value: "general", label: t("Preferences", "偏好"), icon: "settings"},
                                {value: "advanced", label: t("Environment", "环境"), icon: "decoder"}]
                        delegate: AbstractButton {
                            id: tab
                            required property var modelData
                            objectName: "settingsTabs-" + modelData.value
                            readonly property bool current: settingsTab === modelData.value
                            readonly property real nameWidth: tabName.implicitWidth
                            width: Math.max(76, nameWidth + 2 * settingsTabRow.side); height: 48
                            hoverEnabled: true; focusPolicy: Qt.StrongFocus; activeFocusOnTab: current
                            // One tab stop; Left/Right/Home/End move between the tabs and wrap at the ends.
                            Keys.onPressed: function(event) {
                                var i = settingsTabRepeater.model.findIndex(function(m) { return m.value === modelData.value }), n = -1
                                if (event.key === Qt.Key_Right) n = (i + 1) % 3
                                else if (event.key === Qt.Key_Left) n = (i + 2) % 3
                                else if (event.key === Qt.Key_Home) n = 0
                                else if (event.key === Qt.Key_End) n = 2
                                if (n < 0) return
                                settingsTab = settingsTabRepeater.model[n].value; settingsTabRepeater.itemAt(n).forceActiveFocus(); event.accepted = true
                            }
                            text: modelData.label; Accessible.role: Accessible.PageTab; Accessible.name: text
                            onClicked: settingsTab = modelData.value
                            background: Rectangle {
                                radius: theme.radiusMd
                                color: tab.current ? Qt.alpha(theme.text, theme.lite ? 0.07 : 0.09) : tab.hovered ? Qt.alpha(theme.text, 0.04) : "transparent"
                                border.width: tab.visualFocus ? 2 : 0; border.color: theme.accentHover
                            }
                            contentItem: Item {
                                FIcon { anchors.horizontalCenter: parent.horizontalCenter; y: 6; width: 20; height: 20; kind: tab.modelData.icon; weight: 1.7
                                        ink: tab.current ? theme.accent : theme.muted }
                                FText { id: tabName; anchors.horizontalCenter: parent.horizontalCenter; y: 26; text: tab.text
                                        font.pixelSize: theme.micro; font.weight: tab.current ? Font.DemiBold : Font.Medium
                                        color: tab.current ? theme.text : theme.muted }
                            }
                        }
                    }
                }
                Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: theme.border }
            }
            ScrollView {
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar { policy: ScrollBar.AlwaysOff }
                id: settingsScroll
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.bottomMargin: 8; contentWidth: availableWidth; clip: true
                // The list never scrolls sideways; its hidden bar would take the clicks along the bottom edge.
                ColumnLayout {
                    width: settingsScroll.availableWidth - settingsScroll.ScrollBar.vertical.width; spacing: 24
                    // Not while an update is only looked for: its own key says that, and a line here would move the page.
                    FText { objectName: "settingsActionNotice"; visible: !!s.action_notice && s.action_notice !== s.update.check_text && !s.version_refused && s.action_notice !== s.busy_reason; text: s.action_notice || ""; color: theme.muted; Layout.fillWidth: true }
                    FText { objectName: "settingsBusyReason"; visible: s.busy_reason !== s.update.check_text && (!s.can_manage || !s.can_cleanup) && (!s.action_notice || s.action_notice === s.busy_reason); text: s.busy_reason; color: theme.muted; Layout.fillWidth: true }
                    ColumnLayout {
                        Layout.fillWidth: true; visible: settingsTab === "downloads"; spacing: 24
                        FGroup {
                            Layout.fillWidth: true; title: t("Download source", "下载源")
                            FSegmented {
                                id: sourceChoiceGroup; objectName: "sourceChoice"; settle: 500; Layout.fillWidth: true; current: s.source; onPicked: function(value) { backend.selectSource(value) }
                                options: [{value: "auto", label: t("Automatic", "自动选择")}, {value: "official", label: "Hugging Face"}, {value: "hf-mirror", label: t("HF Mirror", "HF 镜像")}, {value: "modelscope", label: t("ModelScope", "魔搭")}]
                            }
                            FText { text: t("Downloads continue from the new source, keeping progress where supported.", "切换后继续下载，支持续传的文件会保留进度。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FDivider {}
                            GridLayout {
                                // The button goes under the words when beside them a word would have to break.
                                Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                                columns: fitsBeside(parent.width - speedTestButton.implicitWidth - columnSpacing, speedTitle.text, speedNote.text) ? 2 : 1
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { id: speedTitle; text: t("Connection speed", "连接速度"); Layout.fillWidth: true }
                                    FText { id: speedNote; text: s.probe.status === "running" ? t("Testing sources: {done}/{total}", "正在测速：{done}/{total}", {done: s.probe.progress?.done || 0, total: s.probe.progress?.total || "…"}) : t("Compare how fast each download source is.", "比较本机下载源速度。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                }
                                FButton { id: speedTestButton; objectName: "speedTestButton"; text: s.probe.status === "running" ? t("Testing…", "测速中…") : t("Test speed", "测速"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.probe.status !== "running"; onClicked: backend.speedTest() }
                            }
                            FText { visible: !!s.probe.error; text: s.probe.error || ""; font.pixelSize: theme.micro; color: theme.danger; Layout.fillWidth: true }
                            FText { visible: !!s.probe.network_unavailable; text: t("No sources reachable. Check your network or connection mode.", "下载源均无法连接，请检查网络或切换连接模式。"); font.pixelSize: theme.micro; color: theme.danger; Layout.fillWidth: true }
                            Repeater {
                                model: s.speeds
                                delegate: RowLayout {
                                    required property var modelData
                                    Layout.fillWidth: true; Layout.preferredHeight: 26; spacing: 12
                                    FText { text: modelData.group; color: theme.muted; font.pixelSize: theme.micro; Layout.preferredWidth: 96 }
                                    FText { text: modelData.source; font.pixelSize: theme.micro; Layout.fillWidth: true; elide: Text.ElideRight; maximumLineCount: 1 }
                                    FText { text: modelData.ok ? modelData.rate : t("Unavailable", "不可用"); color: modelData.ok ? theme.success : theme.disabled; font.pixelSize: theme.micro; font.weight: Font.Medium }
                                }
                            }
                        }
                        FGroup {
                            Layout.fillWidth: true; title: t("Connection", "连接模式")
                            FSegmented {
                                // A keyboard choice is picked where the keys stop: each pick tests and switches the connection.
                                id: proxyModeChoice; objectName: "proxyMode"; settle: 500; Layout.fillWidth: true; current: s.proxy_mode
                                onPicked: function(value) { backend.selectProxyMode(value) }
                                options: [{value: "auto", label: t("Auto (recommended)", "自动（推荐）")}, {value: "proxy", label: t("Proxy only", "仅代理")}, {value: "direct", label: t("Direct only", "仅直连")}]
                            }
                            GridLayout {
                                visible: s.proxy_mode !== "direct"; Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 6
                                // Beside its name while what the empty field says is seen whole, else under it.
                                columns: bodyMetrics.advanceWidth(proxyField.placeholderText) + 32 <= parent.width - Math.max(72, proxyName.implicitWidth) - columnSpacing ? 2 : 1
                                FText { id: proxyName; text: t("Proxy address", "代理地址"); color: theme.muted; font.pixelSize: theme.micro; Layout.minimumWidth: 72 }
                                // Taken where it is left or with Return; what the person types stays when it is no address.
                                FField { id: proxyField; objectName: "proxyAddress"; Layout.fillWidth: true; value: s.field_error.key === "proxy_address" ? undefined : s.proxy_address; placeholderText: t("Use the system proxy", "沿用系统代理"); Accessible.name: t("Proxy address", "代理地址")
                                         onEditingFinished: if (text !== s.proxy_address) backend.edit("proxy_address", text) }
                            }
                            FText { id: proxyWrong; objectName: "proxyAddressError"; readonly property bool wrong: s.proxy_mode !== "direct" && s.field_error.key === "proxy_address"; visible: wrong; text: wrong ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FText {
                                objectName: "proxyAddressNote"; visible: !proxyWrong.wrong      // one line at a time: what is wrong takes its place
                                text: s.proxy_mode === "proxy" && s.proxy_address ? t("Always download through this proxy. No direct fallback.", "始终通过这个代理下载，不尝试直连。") : s.proxy_mode === "proxy" ? t("Use the current proxy. No direct fallback.", "沿用当前代理，不尝试直连。") : s.proxy_mode === "direct" ? t("Download directly, ignoring proxies.", "忽略代理，直接下载。") : t("Compare proxy and direct connections automatically.", "自动测速，择优使用代理或直连。")
                                color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                            }
                        }
                        FGroup {
                            Layout.fillWidth: true; title: t("Hugging Face token · optional", "Hugging Face 令牌 · 可选")
                            FField { Layout.fillWidth: true; echoMode: TextInput.Password; placeholderText: s.token_set ? t("Token set for this session", "本次已设置令牌") : "hf_…"; enabled: !s.busy; onEditingFinished: backend.edit("token", text) }
                            FText { objectName: "tokenError"; visible: s.field_error.key === "token"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            GridLayout {
                                Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 4
                                columns: fitsBeside(parent.width - tokenLinkButton.implicitWidth - columnSpacing, "", tokenNote.text) ? 2 : 1
                                FText { id: tokenNote; text: t("Use your account's download quota. Kept for this session only.", "使用账号下载额度，仅本次打开有效。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                FButton { id: tokenLinkButton; objectName: "tokenLinkButton"; text: t("Get a token ↗", "获取令牌 ↗"); flat: true; rightPadding: 0; rightInset: -10; Layout.alignment: parent.columns === 2 ? Qt.AlignRight | Qt.AlignVCenter : Qt.AlignLeft; implicitHeight: theme.heightSm - 2; font.pixelSize: theme.micro + 1; onClicked: backend.link("https://huggingface.co/settings/tokens") }
                            }
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; visible: settingsTab === "general"; spacing: 24
                        FGroup {
                            Layout.fillWidth: true; title: t("General", "通用")
                            RowLayout {
                                Layout.fillWidth: true; spacing: 12
                                FText { objectName: "settingsLanguageLabel"; text: t("Interface language", "界面语言") + (languageFromFile ? " · Language" : ""); Layout.fillWidth: true }
                                FLanguage {
                                    objectName: "settingsLanguage"
                                    Layout.preferredWidth: implicitWidth; Layout.preferredHeight: implicitHeight
                                    languages: s.languages || []; setting: s.language_setting || "auto"; shown: win.uiLanguage; system: s.system_language || win.uiLanguage
                                    t: win.t
                                    onPicked: function(value) { backend.edit("language", value) }
                                }
                            }
                            FDivider {}
                            GridLayout {
                                // Beside the words while they fit; under them in a narrow window.
                                objectName: "updatesRow"
                                Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                                // The link is one line, so it needs its whole width there.
                                columns: parent.width - checkUpdatesButton.implicitWidth - columnSpacing >= Math.max(updatesTitle.implicitWidth, updatesNote.implicitWidth) ? 2 : 1
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { id: updatesTitle; text: t("Updates", "更新"); Layout.fillWidth: true }
                                    FButton {
                                        id: updatesNote; objectName: "releaseNotesLink"
                                        // As wide as its words where they fit, never holding the row wider than the card.
                                        Layout.fillWidth: true; Layout.maximumWidth: implicitWidth
                                        leftPadding: 0; text: t("Version & release notes", "版本与更新说明") + " · " + releaseVersion(currentRelease); link: true; flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; Layout.alignment: Qt.AlignLeft; onClicked: releaseNotesOpen = true }
                                }
                                FButton { id: checkUpdatesButton; objectName: "checkUpdatesButton"; text: s.update.check_requested ? s.update.check_text : t("Check for updates", "检查更新"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: { manualUpdate = true; backend.checkUpdates("") } }
                            }
                            Repeater {
                                // The version before this one, and the one before that.
                                model: ["back", "earlier"]
                                ColumnLayout {
                                    id: wayBack
                                    required property string modelData
                                    readonly property bool first: modelData === "back"
                                    readonly property string version: (first ? s.previous_version : s.earlier_version) || ""
                                    readonly property var move: versionSwitching && (s.version_switch.direction || "back") === modelData ? s.version_switch : null
                                    readonly property var failure: versionSwitching || refused ? null : backFailure(modelData)
                                    readonly property bool checking: s.version_checking && askedWay === modelData
                                    // Held back by something running, said here until that has ended.
                                    readonly property string refused: !s.version_refused || s.version_refused.direction !== modelData || versionSwitching ? ""
                                        : s.version_refused.reason === "video" ? t("A video is generating. Try again when it finishes.", "视频正在生成，完成后再试。")
                                        : t("A background task is running. You can do this when it finishes.", "后台正在忙，完成后可以操作")
                                    readonly property bool confirming: confirmingWay === modelData
                                    // FreeVideo is open now and the older version opens it again by itself.
                                    readonly property bool starts: !!s.update.rollback && s.update.rollback[modelData + "_starts"] === true
                                    readonly property real download: s.update.rollback && s.update.rollback[modelData + "_download"] ? s.update.rollback[modelData + "_download_bytes"] || 0 : 0
                                    // Of the video model, which that version does not find here; and what the disk lacks for all of it.
                                    readonly property real models: s.update.rollback ? s.update.rollback[modelData + "_model_bytes"] || 0 : 0
                                    readonly property real shortOf: s.update.rollback ? s.update.rollback[modelData + "_short_bytes"] || 0 : 0
                                    readonly property string modelsNote: models > 0 ? [t("To make videos, this version needs another download of about {size}.", "这个版本要另外下载约 {size}，才能生成视频。", {size: bytes(download + models)}),
                                        shortOf > 0 ? t("{short} more disk space is needed.", "磁盘还差 {short}。", {short: bytes(shortOf)}) : ""].filter(Boolean).map(line => (uiLanguage.indexOf("zh") === 0 ? "" : " ") + line).join("") : ""
                                    function go() {
                                        confirmingWay = ""; askedWay = modelData
                                        backend.action((first ? "previous-version" : "earlier-version"), false)
                                    }
                                    visible: !!version; Layout.fillWidth: true; spacing: parent.spacing
                                    FDivider {}
                                    RowLayout {
                                        objectName: wayBack.first ? "previousVersionRow" : "earlierVersionRow"
                                        Layout.fillWidth: true; spacing: 16
                                        ColumnLayout {
                                            Layout.fillWidth: true; spacing: 2
                                            FText { text: wayBack.first ? t("Previous version · {version}", "上一个版本 · {version}", {version: wayBack.version}) : t("Earlier version", "更早的版本") + " · " + wayBack.version; Layout.fillWidth: true }
                                            FText {
                                                objectName: wayBack.first ? "previousVersionNote" : "earlierVersionNote"
                                                text: wayBack.move && wayBack.move.phase === "downloading" && !wayBack.move.preparing ? (percent(wayBack.move) ? t("Downloading {version} · {percent}", "正在下载 {version} · {percent}", {version: wayBack.move.version, percent: percent(wayBack.move)}) : t("Downloading {version}", "正在下载 {version}", {version: wayBack.move.version}))
                                                    : wayBack.move && wayBack.move.preparing && wayBack.move.done > 0 ? (wayBack.move.starts ? t("Going back to {version} · {percent}. FreeVideo restarts on its own when this is done.", "正在退回到 {version} · {percent}，完成后 FreeVideo 会自动重启。", {version: wayBack.move.version, percent: percent(wayBack.move)})
                                                        : t("Going back to {version} · {percent}. Then click Start FreeVideo.", "正在退回到 {version} · {percent}，完成后点击“启动 FreeVideo”。", {version: wayBack.move.version, percent: percent(wayBack.move)}))
                                                    : wayBack.move ? (wayBack.move.starts ? t("Going back to {version}. FreeVideo restarts on its own when this is done.", "正在退回到 {version}，完成后 FreeVideo 会自动重启。", {version: wayBack.move.version})
                                                        : t("Going back to {version}. When this is done, click Launch FreeVideo in the launcher.", "正在退回到 {version}，完成后请在启动器中点击“启动 FreeVideo”。", {version: wayBack.move.version}))
                                                    : wayBack.refused && !wayBack.confirming ? wayBack.refused
                                                    : wayBack.failure ? wayBack.failure.text
                                                    : wayBack.confirming ? (wayBack.starts ? t("Models and videos are kept. FreeVideo restarts on its own afterwards.", "模型和视频都会保留。退回后 FreeVideo 会自动重启。")
                                                        : t("Models and videos are kept. Afterwards, start FreeVideo from the launcher.", "模型和视频都会保留。退回后请在启动器中启动 FreeVideo。")) + wayBack.modelsNote
                                                    : wayBack.download + wayBack.models > 0 ? t("Download about\u00a0{size}", "需下载约\u00a0{size}", {size: bytes(wayBack.download + wayBack.models)})
                                                    : t("Go back to the version you used before. Models and videos are kept.", "回到之前使用的版本。模型和视频都会保留。")
                                                font.pixelSize: theme.micro; color: wayBack.failure ? theme.danger : theme.muted; Layout.fillWidth: true
                                            }
                                        }
                                        FButton {
                                            readonly property string title: t("Go back", "回到此版本")
                                            readonly property bool opened: !!wayBack.failure && reportOpened(wayBack.failure.text + "\n" + wayBack.failure.report, title)
                                            objectName: wayBack.first ? "previousVersionReport" : "earlierVersionReport"
                                            implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                            visible: !!wayBack.failure && !!wayBack.failure.report
                                            text: opened ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !opened; flat: true
                                            onClicked: backend.reportProblem(plainText(wayBack.failure.text) + "\n" + wayBack.failure.report, plainText(title))
                                        }
                                        FButton {
                                            // Until the switch itself begins: this version stays as it is.
                                            objectName: wayBack.first ? "previousVersionCancel" : "earlierVersionCancel"
                                            implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                            visible: !!wayBack.move && wayBack.move.phase === "downloading"
                                            text: t("Cancel", "取消")
                                            onClicked: backend.action("cancel-version", false)
                                        }
                                        FButton {
                                            objectName: wayBack.first ? "previousVersionButton" : "earlierVersionButton"
                                            implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                            // While it can still be cancelled there is that one key; how far it is stands in the words.
                                            visible: !wayBack.move || wayBack.move.phase !== "downloading"
                                            text: wayBack.move ? t("Switching…", "正在切换…") : wayBack.checking ? t("Checking…", "正在检查…")
                                                : wayBack.failure ? t("Retry", "重试")
                                                : wayBack.confirming ? t("Confirm", "确认退回") : t("Go back", "回到此版本")
                                            enabled: !s.busy && !versionSwitching && !s.version_checking
                                            onClicked: {
                                                if ((!wayBack.failure || wayBack.again > 0) && !wayBack.confirming) { confirmingWay = wayBack.modelData; confirmReset.restart(); return }
                                                wayBack.go()
                                            }
                                        }
                                    }
                                }
                            }
                            ColumnLayout {
                                // An installation from offline packages has no way back: the row says so and has no button.
                                objectName: "offlineVersionRow"
                                visible: !!(s.update.rollback && s.update.rollback.offline); Layout.fillWidth: true; spacing: parent.spacing
                                FDivider {}
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { text: t("Previous version", "上一个版本"); Layout.fillWidth: true }
                                    FText {
                                        objectName: "offlineVersionNote"; Layout.fillWidth: true; color: theme.muted; font.pixelSize: theme.micro
                                        text: t("Offline installations cannot go back to an earlier version yet.", "离线安装暂不支持退回。")
                                    }
                                }
                            }
                            FDivider {}
                            RowLayout {
                                Layout.fillWidth: true; spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { text: t("Download cache", "下载缓存"); Layout.fillWidth: true }
                                    FText {
                                        objectName: "cleanupStatus"; Layout.fillWidth: true; font.pixelSize: theme.micro
                                        color: s.cleanup.status === "error" ? theme.danger : s.cleanup.status === "complete" && !s.cleanup.skipped && s.cleanup.released_bytes > 0 ? theme.success : theme.muted
                                        text: s.cleanup.status === "scanning" ? t("Checking…", "正在检查…") :
                                            s.cleanup.status === "cleaning" ? t("Cleaning…", "正在清理…") :
                                            s.cleanup.status === "ready" ? (s.cleanup.bytes > 0 ? t("About {size} can be freed. Models, environments and videos are kept.", "约 {size} 可清理，保留模型、运行环境和视频。", {size: bytes(s.cleanup.bytes)}) : t("Nothing to clean", "暂无可清理的下载缓存")) :
                                            s.cleanup.status === "complete" ? (s.cleanup.in_use ? t("Freed {size}. Some files are in use and were kept.", "已释放 {size}。部分文件正在使用，已保留。", {size: bytes(s.cleanup.released_bytes || 0)}) :
                                                                  s.cleanup.skipped ? t("Freed {size}. Some files changed; check again.", "已释放 {size}。部分文件已变化，请重新检查。", {size: bytes(s.cleanup.released_bytes || 0)})
                                                                  : t("Freed {size}.", "已释放 {size}。", {size: bytes(s.cleanup.released_bytes || 0)})) :
                                            s.cleanup.status === "busy" ? t("Another task is using these files. Try again when it finishes.", "其他任务正在使用这些文件，完成后可重试。") :
                                            s.cleanup.status === "error" ? (s.cleanup.message || t("Cleanup could not finish. Check again to retry.", "清理未完成，可重新检查后再试。")) :
                                            t("Installation files kept for repairs. Models, environments and videos are never removed.", "安装时缓存的文件，清理时不会删除模型、运行环境和视频。")
                                    }
                                }
                                FButton {
                                    objectName: "scanCacheButton"; visible: !(s.cleanup.status === "ready" && s.cleanup.bytes > 0)
                                    text: s.cleanup.status === "idle" ? t("Check", "检查") : t("Check again", "重新检查")
                                    implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                    enabled: s.can_cleanup && ["scanning", "cleaning"].indexOf(s.cleanup.status) < 0
                                    onClicked: backend.cleanupDownloads(false)
                                }
                                FButton {
                                    objectName: "clearCacheButton"; visible: s.cleanup.status === "ready" && s.cleanup.bytes > 0
                                    text: t("Clean…", "清理…"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                    enabled: s.can_cleanup; onClicked: cleanupConfirm = true
                                }
                            }
                            FText { visible: !!s.cleanup.error; text: s.cleanup.error || ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        }
                        FGroup {
                            Layout.fillWidth: true; title: t("Storage", "存储")
                            visible: !!s.archives || !!s.archives_done || !!s.archives_failed || ["available", "low-disk", "downloading", "downloaded", "switching", "releasing", "releasable", "complete", "failed"].indexOf(upgrade.status) >= 0
                            RowLayout {
                                objectName: "archivesStorageRow"
                                visible: !!s.archives
                                spacing: 12; Layout.fillWidth: true
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { objectName: "archivesStorageTitle"; text: t("Offline package ZIPs", "离线包压缩包"); Layout.fillWidth: true }
                                    FText { objectName: "archivesStorageOffer"; text: s.archives || ""; color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                }
                                FButton { objectName: "deleteArchives"; visible: !confirmArchives; text: s.archives_busy ? t("Deleting…", "正在删除…") : t("Delete", "删除"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.can_delete_archives; onClicked: confirmArchives = true }
                            }
                            // The user's own files, and not recoverable: confirm in place.
                            RowLayout {
                                visible: !!s.archives && confirmArchives; spacing: 8; Layout.fillWidth: true
                                FText { objectName: "archivesConfirm"; text: s.archives_confirm || ""; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                FButton { objectName: "confirmDeleteArchives"; text: t("Delete", "删除"); danger: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.can_delete_archives; onClicked: { confirmArchives = false; backend.action("delete_archives", false) } }
                                FButton { objectName: "cancelDeleteArchives"; text: t("Cancel", "取消"); flat: true; implicitHeight: theme.heightSm; enabled: !s.archives_busy; onClicked: confirmArchives = false }
                            }
                            FText { objectName: "archivesStorageDone"; visible: !!s.archives_done; text: s.archives_done || ""; color: theme.success; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FText { objectName: "archivesStorageFailed"; visible: !!s.archives_failed; text: s.archives_failed || ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            RowLayout {
                                objectName: "modelStorageRow"
                                visible: ["available", "low-disk", "downloading", "downloaded", "switching", "releasing", "releasable", "complete", "failed"].indexOf(upgrade.status) >= 0 && !(fastModelAsked && backend.accelShown)
                                Layout.fillWidth: true; spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { text: t("Video model", "视频模型"); Layout.fillWidth: true }
                                    FText {
                                        objectName: "modelStorageStatus"; Layout.fillWidth: true; font.pixelSize: theme.micro; color: theme.muted; wrapMode: Text.WordWrap
                                        text: upgrade.status === "available" && upgradeForFast
                                                    ? t("A model that supports the Fast level: about {size} to download; on this GPU, the other levels are about 6–8% slower with it.",
                                                        "支持极速档的模型：下载约 {size}；在这张显卡上，换用后其他档位约慢 6–8%。", {size: bytes(upgrade.download_bytes)})
                                            : upgrade.status === "available" ? (upgrade.release_bytes
                                                    ? t("A faster model is available: about {size} to download, about {freed} freed afterwards.", "有更快的模型：下载约 {size}，完成后删除旧模型，释放约 {freed}。",
                                                        {size: bytes(upgrade.download_bytes), freed: bytes(upgrade.release_bytes)})
                                                    : t("A faster model is available: about {size} to download.", "有更快的模型：下载约 {size}。", {size: bytes(upgrade.download_bytes)}))
                                            : upgrade.status === "releasable" ? (oldModelOnly
                                                    ? t("The old model is no longer used; about {size} can be freed.", "旧模型已不再使用，删除可释放约 {size}。", {size: bytes(upgrade.release_bytes)})
                                                    : t("Unused model files: about {size}", "没在使用的模型文件约 {size}", {size: bytes(upgrade.release_bytes)}))
                                            : upgradeHeadline()
                                    }
                                }
                                FButton {
                                    objectName: "modelStorageButton"; visible: upgrade.status === "available" || upgrade.status === "releasable"
                                    text: upgrade.status === "releasable" ? t("Remove…", "删除…") : upgradeForFast ? t("Switch model", "更换模型") : t("Upgrade", "升级")
                                    implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                    enabled: s.can_manage && !upgrade.busy
                                    onClicked: upgrade.status === "releasable" ? releaseConfirm = true : backend.upgradeModel()
                                }
                            }
                        }
                        // Mac generation shares unified memory and has no compatibility levels.
                        FGroup {
                            Layout.fillWidth: true; title: t("Local network", "局域网")
                            FSwitch { id: lanAccess; objectName: "lanAccessSwitch"; Layout.fillWidth: true; text: t("LAN access", "局域网访问"); checked: !!s.form.lan_access; enabled: !s.busy; onToggled: backend.edit("lan_access", checked) }
                            // Only where LAN access was opened on one address of this computer.
                            Flow {
                                objectName: "lanOneAddress"; visible: !!s.form.lan_access && !!s.lan_one; Layout.fillWidth: true; spacing: 12
                                FText { objectName: "lanOneText"; text: s.lan_one_away ? t("%1 is no longer an address of this computer. Other devices cannot open FreeVideo.", "%1 已不是这台电脑的地址，其他设备打不开").arg(s.lan_one || "") : t("Other devices can only use %1", "其他设备只能用 %1 打开").arg(s.lan_one || ""); color: s.lan_one_away ? theme.warning : theme.text; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width); height: Math.max(20, implicitHeight); verticalAlignment: Text.AlignVCenter }
                                FButton { objectName: "lanEveryAddress"; text: t("Use all addresses", "改为所有地址"); link: true; flat: true; flushLeft: true; implicitHeight: 20; font.pixelSize: theme.micro; enabled: !s.busy; onClicked: backend.edit("lan_every", true) }
                            }
                            FText { objectName: "lanAccessMessage"; text: s.lan_message || ""; visible: !!text; color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FText { objectName: "lanAccessHint"; text: s.lan_password_set ? t("When on, other devices on the same network can open FreeVideo with the link below and enter the password the first time.", "开启后，同一网络中的其他设备可以用下面的链接打开 FreeVideo，第一次打开时要输入密码。") : t("When on, other devices on the same network can open FreeVideo with the link below. Anyone with the link can use it, so keep it private.", "开启后，同一网络中的其他设备可以用下面的链接打开 FreeVideo。拿到链接的人都能使用，请勿公开。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            // The Chinese line breaks after the comma, keeping the second half whole.
                            Flow {
                                objectName: "lanFirewallHint"
                                visible: Qt.platform.os === "windows" && !!s.form.lan_access && !s.lan_one_away && !(s.lan_qr && s.lan_qr.length > 0)
                                Layout.fillWidth: true
                                // The whole sentence in English (and in a language file that translates it whole); Chinese
                                // has two halves, each through t(), the second only where the first stops at the comma.
                                FText { objectName: "lanFirewallFirst"; text: t("Windows will ask for permission. Check \"Private networks\", then click \"Allow access\".", "Windows 会弹出确认框，"); color: theme.muted; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width); wrapMode: Text.WordWrap }
                                FText { objectName: "lanFirewallSecond"; text: t("Check \"Private networks\", then click \"Allow access\".", "请勾选“专用网络”，再点“允许访问”。"); visible: uiLanguage.indexOf("zh") === 0; color: theme.muted; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width); wrapMode: Text.WordWrap }
                            }
                            GridLayout {
                                id: lanQrRow; objectName: "lanQrRow"
                                visible: !!s.lan_qr && s.lan_qr.length > 0
                                Layout.fillWidth: true; columnSpacing: 16; rowSpacing: 12
                                // The minimum launcher width stacks the code above its text.
                                columns: parent.width < 460 ? 1 : 2
                                FQrCode { objectName: "lanQr"; rows: s.lan_qr || []; Layout.alignment: Qt.AlignTop }
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 10
                                    FText { objectName: "lanQrHint"; text: t("Connect your phone to the same Wi-Fi, then scan with its camera. You can also copy the link to another device.", "手机连同一个 Wi-Fi 后用相机扫码，也可以复制链接到其他设备打开。"); Layout.fillWidth: true }
                                    RowLayout {
                                        Layout.fillWidth: true; spacing: 8
                                        FField { objectName: "lanQrLink"; Layout.fillWidth: true; readOnly: true; text: firstLanLink(); onTextChanged: cursorPosition = 0; Component.onCompleted: cursorPosition = 0 }
                                        FButton { objectName: "lanQrCopy"; text: t("Copy link", "复制链接"); onClicked: backend.copy(firstLanLink()) }
                                    }
                                }
                            }
                            Repeater {
                                // More than one network address: the others stay available.
                                model: (s.access_links || []).slice(1)
                                delegate: RowLayout {
                                    required property string modelData
                                    Layout.fillWidth: true; spacing: 8
                                    FField { Layout.fillWidth: true; readOnly: true; text: modelData; onTextChanged: cursorPosition = 0; Component.onCompleted: cursorPosition = 0 }
                                    FButton { text: t("Copy link", "复制链接"); onClicked: backend.copy(modelData) }
                                }
                            }
                            FDivider { visible: lanPasswordRow.visible }
                            ColumnLayout {
                                id: lanPasswordRow; objectName: "lanPasswordRow"
                                onVisibleChanged: if (!visible) lanPasswordEditing = false
                                visible: !!s.form.lan_access && !!s.lan_password_available
                                Layout.fillWidth: true; spacing: 10
                                GridLayout {
                                    Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                                    columns: lanPasswordRow.parent.width < 460 ? 1 : 2
                                    ColumnLayout {
                                        Layout.fillWidth: true; spacing: 2
                                        FText { text: t("Password", "密码"); Layout.fillWidth: true }
                                        FText { text: t("Optional. Once set, other devices enter it the first time they open FreeVideo. Not needed on this computer.", "可选。设置后，其他设备第一次打开时要输入，本机不用。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                    }
                                    RowLayout {
                                        visible: !lanPasswordEditing
                                        Layout.alignment: Qt.AlignRight | Qt.AlignVCenter; spacing: 8
                                        FText { objectName: "lanPasswordStatus"; text: s.lan_password_set ? t("On", "已设置") : t("Not set", "未设置"); color: theme.muted }
                                        FButton { objectName: "lanPasswordSet"; visible: !s.lan_password_set; text: t("Set password", "设置密码"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: !lanPasswordEditing; onClicked: { lanPasswordEditing = true; lanPasswordShown = false; lanPasswordInput.text = ""; lanPasswordInput.forceActiveFocus() } }
                                        FButton { objectName: "lanPasswordChange"; visible: s.lan_password_set; text: t("Change", "修改"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: !lanPasswordEditing; onClicked: { lanPasswordEditing = true; lanPasswordShown = false; lanPasswordInput.text = ""; lanPasswordInput.forceActiveFocus() } }
                                        FButton { objectName: "lanPasswordRemove"; visible: s.lan_password_set; text: t("Remove", "移除"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: { lanPasswordEditing = false; backend.removeLanPassword() } }
                                    }
                                }
                                GridLayout {
                                    objectName: "lanPasswordEditor"
                                    visible: lanPasswordEditing; Layout.fillWidth: true; columnSpacing: 8; rowSpacing: 8
                                    columns: lanPasswordRow.parent.width < 460 ? 1 : 2
                                    FField {
                                        id: lanPasswordInput; objectName: "lanPasswordField"; Layout.fillWidth: true
                                        echoMode: lanPasswordShown ? TextInput.Normal : TextInput.Password
                                        rightPadding: 40
                                        Accessible.name: t("Password", "密码")
                                        onAccepted: if (text.length >= (s.lan_password_min || 6)) lanPasswordSave.clicked()
                                        FButton {
                                            objectName: "lanPasswordEye"; flat: true; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                            width: 36; height: parent.height - 8; leftPadding: 0; rightPadding: 0
                                            Accessible.name: lanPasswordShown ? t("Hide", "隐藏") : t("Show", "显示")
                                            contentItem: FIcon { kind: lanPasswordShown ? "eyeoff" : "eye"; ink: theme.muted; implicitWidth: 16; implicitHeight: 16 }
                                            onClicked: lanPasswordShown = !lanPasswordShown
                                        }
                                    }
                                    RowLayout {
                                        Layout.alignment: Qt.AlignRight | Qt.AlignVCenter; spacing: 8
                                        FButton { objectName: "lanPasswordCancel"; text: t("Cancel", "取消"); onClicked: { lanPasswordEditing = false; lanPasswordInput.text = "" } }
                                        FButton { id: lanPasswordSave; objectName: "lanPasswordSave"; primary: true; text: t("Save", "保存"); enabled: lanPasswordInput.text.length >= (s.lan_password_min || 6); onClicked: { backend.setLanPassword(lanPasswordInput.text); lanPasswordInput.text = ""; lanPasswordEditing = false } }
                                    }
                                }
                            }
                            FText { objectName: "lanRemedyHint"; visible: Qt.platform.os === "windows" && !!s.form.lan_access; text: t("Phone can't open it? Set this computer's Wi-Fi to \"Private\", then in Windows Security allow Python on private networks under \"Allow an app through firewall\".", "手机打不开？请把电脑连的 Wi-Fi 设为“专用网络”，并在 Windows 安全中心的“允许应用通过防火墙”里勾选 Python 的“专用”。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        }
                        FGroup {
                            Layout.fillWidth: true; title: t("Compatibility", "兼容性"); visible: Qt.platform.os !== "osx"
                            RowLayout {
                                Layout.fillWidth: true
                                FText { text: t("Level", "档位"); Layout.fillWidth: true }
                                // The level's name: the word before " · " in compatibility.LEVELS.
                                FText { objectName: "compatibilityLevel"; text: s.compatibility.available && s.compatibility.levels && s.compatibility.levels[s.compatibility.level || 0] ? t(s.compatibility.levels[s.compatibility.level || 0].en.split(" · ")[0], s.compatibility.levels[s.compatibility.level || 0].zh.split(" · ")[0]) : ""; color: s.compatibility.available ? theme.accent : theme.disabled; font.weight: Font.DemiBold }
                            }
                            FSlider { objectName: "compatibilitySlider"; Layout.fillWidth: true; from: 0; to: 3; stepSize: 1; value: s.compatibility.level || 0; enabled: s.compatibility.available && !s.busy; snapMode: Slider.SnapAlways; onMoved: backend.compatibilityLevel(Math.round(value)) }
                            FText { objectName: "compatibilityNote"; text: s.compatibility.available ? t("Applies to the next generation; higher levels are slower and may slightly change the picture.", "从下次生成起生效，档位越高越慢，画面可能略有变化。") : s.compatibility.checked ? t("This computer's GPU could not be identified, so the level cannot be changed for now.", "未能识别这台电脑的显卡，暂时不能调整兼容档位。")
                                  : t("Available after the hardware check.", "完成硬件检查后可调整。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FDivider {}
                            FSwitch { objectName: "compatibilityAutomatic"; Layout.fillWidth: true; text: t("Raise the level automatically after an unexpected interruption", "异常中断后自动提高兼容档位"); checked: !!s.compatibility.automatic; enabled: s.compatibility.available && !s.busy; onToggled: backend.compatibility(s.compatibility.level, checked) }
                        }
                        FButton { objectName: "licensesLink"; text: t("Qt notices & licenses ↗", "Qt 组件与许可证 ↗"); flat: true; implicitHeight: theme.heightSm; leftPadding: 16; font.pixelSize: theme.micro; onClicked: backend.link("https://doc.qt.io/qt-6/licenses-used-in-qt.html") }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; visible: settingsTab === "advanced"; spacing: 24; enabled: s.can_manage
                        FGroup {
                            Layout.fillWidth: true; title: t("Folders · optional", "目录 · 可选"); enabled: !s.portable
                            FText { text: t("Engine folder", "引擎目录"); font.pixelSize: theme.micro; color: theme.muted }
                            RowLayout { Layout.fillWidth: true; spacing: 8; FField { Layout.fillWidth: true; value: s.form.engine; placeholderText: t("Automatic", "自动选择"); onEditingFinished: backend.edit("engine", text) } FButton { objectName: "engineBrowse"; text: t("Browse…", "浏览…"); enabled: s.can_manage; implicitHeight: theme.height + 4; onClicked: backend.browse("engine") } }
                            FText { objectName: "engineError"; visible: s.field_error.key === "engine"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                            FText { text: t("Python environment", "Python 环境"); font.pixelSize: theme.micro; color: theme.muted; Layout.topMargin: 4 }
                            FField { Layout.fillWidth: true; value: s.form.python; placeholderText: Qt.platform.os === "windows" ? t("Path to python.exe", "python.exe 的路径") : t("Path to python", "python 的路径"); onEditingFinished: backend.edit("python", text) }
                        }
                        FGroup {
                            Layout.fillWidth: true; title: t("Server address", "服务地址")
                            FField { objectName: "listenAddress"; Layout.fillWidth: true; value: s.form.url; enabled: !s.form.lan_access; onEditingFinished: backend.edit("url", text) }
                            FText { objectName: "addressError"; visible: s.field_error.key === "url"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FText { objectName: "listenAddressHint"; text: s.form.lan_access && s.lan_one ? t("Other devices can only use %1. Change it under \"Local network\" in Preferences.", "其他设备只能用 %1 打开，可在“偏好”的“局域网”里改。").arg(s.lan_one) : t("Entering 0.0.0.0 or this computer's LAN IP turns on \"LAN access\"; other devices then need its link.", "填 0.0.0.0 或本机的局域网 IP，会开启“局域网访问”，其他设备要用它的链接打开。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FText { visible: Qt.platform.os === "windows"; text: t("Windows will ask for permission. Check \"Private networks\", then click \"Allow access\".", "Windows 会弹出确认框，请勾选“专用网络”，再点“允许访问”。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            // Programs on other computers (scripts, assistants): off until switched on here, and only while LAN access is on.
                            FDivider { visible: !!s.lan_password_available }
                            FSwitch {
                                objectName: "lanProgramsSwitch"; visible: !!s.lan_password_available; Layout.fillWidth: true
                                text: t("Allow programs on other computers", "允许其他电脑上的程序使用")
                                unavailable: !s.form.lan_access; checked: !unavailable && !!s.lan_programs
                                detail: unavailable ? t("Turn on LAN access under \"Preferences\" first.", "需要先在“偏好”里开启局域网访问。")
                                    : s.lan_programs_ended ? t("Off. The old key no longer works; turning this on again makes a new one.", "已关闭，原来的密钥已失效。再次开启会生成新的密钥。")
                                    : t("Lets scripts and AI assistants on other computers make images and videos. Opening FreeVideo in a browser does not need this.", "供其他电脑上的脚本和 AI 助手生成图片和视频。用浏览器打开 FreeVideo 不需要开启。")
                                failure: unavailable ? "" : s.lan_programs_message || ""
                                onAsked: goToLanAccess()
                                // What is shown is what was saved, also when saving failed.
                                onToggled: { if (!unavailable) backend.lanPrograms(checked ? "on" : "off"); checked = Qt.binding(function() { return !unavailable && !!s.lan_programs }) }
                            }
                            GridLayout {
                                id: lanPrograms; objectName: "lanProgramsKey"; visible: !!s.lan_password_available && !!s.form.lan_access && !!s.lan_programs
                                onVisibleChanged: if (!visible) lanProgramsReplacing = false
                                Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                                columns: parent.width < 460 ? 1 : 2
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { text: t("Address and connection key", "地址和连接密钥"); Layout.fillWidth: true }
                                    FText { objectName: "lanProgramsNote"; text: t("A program with the address and key can make images and videos on this computer, but cannot see your existing creations. Turn this on only in a network you trust.", "拿到地址和密钥的程序可以用这台电脑生成图片和视频，但看不到已有的作品。只在信任的网络中开启。")
                                            color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                }
                                RowLayout {
                                    Layout.alignment: Qt.AlignRight | Qt.AlignVCenter; spacing: 8
                                    FButton { objectName: "lanProgramsReplace"; text: t("Replace", "更换"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: lanProgramsReplacing = true }
                                    FButton {
                                        id: lanProgramsCopy; objectName: "lanProgramsCopy"; property bool done: false
                                        text: done ? t("Copied", "已复制") : t("Copy", "复制"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                        Layout.minimumWidth: Math.max(lanProgramsCopyWord.width, lanProgramsCopiedWord.width) + leftPadding + rightPadding
                                        enabled: (s.access_links || []).length > 0
                                        onClicked: if (backend.copyLanPrograms()) { done = true; lanProgramsCopyTimer.restart() }
                                        TextMetrics { id: lanProgramsCopyWord; font: lanProgramsCopy.font; text: t("Copy", "复制") }
                                        TextMetrics { id: lanProgramsCopiedWord; font: lanProgramsCopy.font; text: t("Copied", "已复制") }
                                        Timer { id: lanProgramsCopyTimer; interval: 1500; onTriggered: lanProgramsCopy.done = false }
                                    }
                                }
                            }
                        }
                        FGroup {
                            Layout.fillWidth: true; title: t("Maintenance", "维护"); enabled: !s.portable
                            FSwitch { Layout.fillWidth: true; text: t("Create a separate environment", "创建独立的运行环境"); checked: s.form.separate; onToggled: backend.edit("separate", checked) }
                            FDivider {}
                            RowLayout {
                                Layout.fillWidth: true; spacing: 16
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { text: t("Repair FreeVideo", "修复 FreeVideo"); Layout.fillWidth: true; color: s.can_repair ? theme.text : theme.disabled }
                                    FText {
                                        visible: s.can_repair
                                        text: t("Checks this installation and reinstalls anything missing or changed. Models and videos are kept.", "检查这份安装，重新安装缺失或被改动的部分。模型和视频都会保留。")
                                        font.pixelSize: theme.micro; color: theme.muted; Layout.fillWidth: true
                                    }
                                }
                                FButton { objectName: "repairButton"; text: t("Repair", "修复"); enabled: s.can_repair; onClicked: { settingsOpen = false; backend.action("repair", false) } }
                            }
                        }
                    }
                    Rectangle {
                        visible: !!s.error && !!((s.failure.title || "") + (s.failure.action || s.failure.detail || "")); Layout.fillWidth: true; implicitHeight: settingsError.implicitHeight + 32; radius: theme.radiusMd; color: theme.dangerSubtle; border.color: theme.dangerLine
                        ColumnLayout {
                            id: settingsError; x: 16; y: 16; width: parent.width - 32; spacing: 8
                            FText { objectName: "settingsFailureText"; text: holdNames(s.failure.title + "\n" + (s.failure.action || s.failure.detail)); color: theme.danger; font.pixelSize: theme.micro + 1; Layout.fillWidth: true }
                            FText { objectName: "settingsFailureSources"; visible: !!s.failure.sources; text: sourceLines(s.failure.sources); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            TextEdit {
                                objectName: "settingsFailurePath"; visible: !!s.failure.path; text: s.failure.path || ""; font.family: backend.fontFamily
                                readOnly: true; selectByMouse: true; wrapMode: Text.WrapAnywhere; textFormat: TextEdit.PlainText
                                color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                                selectionColor: theme.accentDim; selectedTextColor: theme.text
                            }
                            Flow {
                                Layout.fillWidth: true; spacing: 8
                                // The keys the sentence above may name, first; elsewhere they stand on the failure card or at the foot of the page.
                                FButton { objectName: "settingsCopyAddress"; visible: !!s.unopened; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; text: t("Copy address", "复制地址"); onClicked: backend.copy(s.unopened) }
                                FButton { objectName: "settingsRetry"; visible: !!s.retry_kind && !noRetryCard; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; text: retryText(); enabled: !s.busy && !s.setup_pending
                                          onClicked: { settingsOpen = false; if (consentMissing) showConsent(); else backend.action("retry", accepted) } }
                                FButton { visible: driverCard; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; text: t("Open driver download page ↗", "打开驱动下载页 ↗"); onClicked: openDriverPage() }
                                FButton { visible: s.failure.kind === "vc-runtime"; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; text: t("Download runtime ↗", "下载运行库 ↗"); onClicked: openRuntimePage() }
                                FButton { text: t("Copy details", "复制详情"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: backend.copy(s.error) }
                                FButton { text: t("Export report", "导出报告"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.report.status !== "running"; onClicked: startReportExport() }
                                FButton { objectName: "settingsReportProblem"; visible: !unsupportedGpu && s.failure.kind !== "engine-folder-denied" && s.failure.kind !== "folder-name-invalid" && s.failure.kind !== "vc-runtime" && s.failure.kind !== "python-file-blocked"; text: reportOpened(s.error, s.failure.title || "") ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.error, s.failure.title || ""); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: backend.reportProblem(plainText(s.error), plainText(s.failure.title || "")) }
                            }
                            FText {
                                visible: s.report.status !== "idle" && s.report.status !== "ready"; Layout.fillWidth: true; font.pixelSize: theme.micro; color: theme.muted
                                text: s.report.status === "running" ? t("Exporting full logs…", "正在导出完整日志…") + (s.report.files > 0 ? t(" · {count} files packed", " · 已打包 {count} 个文件", {count: s.report.files}) : "") :
                                    s.report.status === "error" ? s.report.error : t("Saved: {path}", "已保存：{path}", {path: s.report.path})
                            }
                        }
                    }
                }
            }
        }
    }

    FPopup {
        objectName: "diskDialog"; visible: diskDialogOpen && !!disk; onClosed: diskDialogOpen = false
        width: Math.min(480, win.width - 40); closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        height: Math.min(diskContents.implicitHeight + padding * 2, win.height - 48)
        contentItem: ColumnLayout {
            id: diskContents; spacing: 12
            FText { text: t("Choose a disk", "选择安装硬盘"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
            FText { objectName: "diskDialogText"; Layout.fillWidth: true; color: theme.muted; font.pixelSize: theme.micro + 1
                    text: (disk && disk.need ? t("This installation needs about {size}.\n", "这次安装需要约 {size}。\n", {size: disk.need}) : "")
                          + t("FreeVideo is installed in a FreeVideo folder on the disk you choose.", "FreeVideo 会装在所选硬盘的 FreeVideo 文件夹里。") }
            Repeater {
                model: diskChoices
                delegate: Rectangle {
                    required property var modelData
                    objectName: "diskRow-" + modelData.name
                    Layout.fillWidth: true; implicitHeight: Math.max(52, diskRowText.implicitHeight + 20); radius: theme.radiusSm
                    color: diskArea.containsMouse && modelData.enough ? theme.hover : theme.bg
                    border.color: diskArea.containsMouse && modelData.enough ? theme.sheen : theme.border
                    opacity: modelData.enough ? 1 : 0.55
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 14; spacing: 12
                        FIcon { kind: "disk"; ink: modelData.enough ? theme.accent : theme.muted; Layout.preferredWidth: 18; Layout.preferredHeight: 18 }
                        ColumnLayout {
                            id: diskRowText; Layout.fillWidth: true; spacing: 2
                            FText { text: modelData.name; font.weight: Font.DemiBold; Layout.fillWidth: true }
                            FText { visible: !modelData.enough; Layout.fillWidth: true; color: theme.danger; font.pixelSize: theme.micro
                                    text: modelData.problem === "exfat" ? t("Cannot install", "无法安装")
                                        : modelData.problem === "fat32" ? t("Cannot install", "无法安装")
                                        : t("Not enough space", "空间不够") }
                        }
                        FText { text: t("{free} available", "可用 {free}", {free: modelData.free}); color: theme.muted; font.pixelSize: theme.micro + 1; font.features: { "tnum": 1 }; wrapMode: Text.NoWrap; Layout.alignment: Qt.AlignVCenter }
                    }
                    MouseArea {
                        id: diskArea; anchors.fill: parent; hoverEnabled: true; enabled: modelData.enough && !s.busy
                        cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                        onClicked: { diskDialogOpen = false; backend.useDisk(modelData.path) }
                    }
                    Accessible.role: Accessible.Button; Accessible.name: modelData.name
                }
            }
            RowLayout {
                Layout.fillWidth: true; Layout.topMargin: 4; spacing: 8
                FButton { text: t("Choose a folder…", "选择文件夹…"); enabled: s.can_manage; flat: true; onClicked: { diskDialogOpen = false; backend.browse("destination") } }
                Item { Layout.fillWidth: true }
                FButton { text: t("Cancel", "取消"); onClicked: diskDialogOpen = false }
            }
        }
    }

    FPopup {
        id: modelDialog; objectName: "modelDialog"
        visible: modelInfoOpen; onClosed: modelInfoOpen = false
        width: Math.min(940, win.width-50)
        readonly property real maximumHeight: Math.min(680, win.height-48)
        implicitHeight: Math.min(maximumHeight, modelContent.implicitHeight + topPadding + bottomPadding)
        contentItem: ColumnLayout {
            id: modelContent; spacing: 12
            ScrollView {
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar {}
                id: modelScroll; objectName: "downloadListScroll"
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumWidth: 0; Layout.minimumHeight: 0
                implicitHeight: downloadBody.implicitHeight
                clip: true; contentWidth: availableWidth
                ColumnLayout {
                    id: downloadBody; width: modelScroll.availableWidth - modelScroll.ScrollBar.vertical.width; spacing: 12
                    FText { text: downloads.copy.title; font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
                    FText { objectName: "downloadListTotal"; visible: downloads.available; text: downloads.total; font.weight: Font.DemiBold; color: theme.accent; Layout.fillWidth: true }
                    FText { objectName: "videoModelGuide"; text: downloads.copy.guide; color: theme.muted; Layout.fillWidth: true; font.pixelSize: theme.micro + 1 }
                    FText { objectName: "downloadListCheck"; visible: !downloads.available && !s.download_list.inspection_error; text: s.download_list.checking ? downloads.copy.checking : downloads.copy.unavailable; Layout.fillWidth: true; color: theme.muted }
                    FText { objectName: "downloadListReuse"; visible: downloads.available && text.length > 0; text: downloads.reused; color: theme.success; Layout.fillWidth: true; font.pixelSize: theme.micro + 1 }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 8
                        Repeater {
                            model: downloads.available ? downloads.groups : []
                            delegate: ColumnLayout {
                                id: downloadGroup
                                required property var modelData
                                readonly property bool expanded: !!win.downloadExpanded[modelData.id]
                                Layout.fillWidth: true; spacing: 4
                                FButton {
                                    id: groupButton
                                    objectName: "downloadGroup-" + downloadGroup.modelData.id
                                    text: (downloadGroup.expanded ? "−  " : "+  ") + downloadGroup.modelData.title
                                    Accessible.name: text + " · " + downloadGroup.modelData.summary
                                    Layout.fillWidth: true; flat: true; leftPadding: 8; rightPadding: 8
                                    contentItem: RowLayout {
                                        spacing: 8
                                        FText { objectName: groupButton.objectName + "-title"; text: groupButton.text; font: groupButton.font; Layout.fillWidth: true; horizontalAlignment: Text.AlignLeft; color: groupButton.hovered ? theme.text : theme.muted }
                                        FText { objectName: groupButton.objectName + "-summary"; text: downloadGroup.modelData.summary; font: groupButton.font; horizontalAlignment: Text.AlignRight; color: theme.muted }
                                    }
                                    onClicked: {
                                        var expanded = Object.assign({}, win.downloadExpanded)
                                        expanded[downloadGroup.modelData.id] = !downloadGroup.expanded
                                        win.downloadExpanded = expanded
                                    }
                                }
                                Loader {
                                    active: downloadGroup.expanded; visible: active; Layout.fillWidth: true
                                    sourceComponent: ColumnLayout {
                                        spacing: 2
                                        Repeater {
                                            model: downloadGroup.modelData.files
                                            delegate: RowLayout {
                                                required property var modelData; required property int index
                                                objectName: "downloadFile-" + downloadGroup.modelData.id + "-" + index
                                                Layout.fillWidth: true; spacing: 8
                                                FText { objectName: parent.objectName + "-name"; text: modelData.name; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1; font.pixelSize: theme.micro }
                                                FText { text: modelData.size; Layout.preferredWidth: 104; font.pixelSize: theme.micro; color: theme.muted; horizontalAlignment: Text.AlignRight }
                                                FButton { objectName: "downloadHF-" + downloadGroup.modelData.id + "-" + index; text: "Hugging Face ↗"; flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro; onClicked: backend.link(modelData.hf_url) }
                                                Item {
                                                    id: mirrorSlot
                                                    readonly property var file: modelData
                                                    readonly property string suffix: downloadGroup.modelData.id + "-" + index
                                                    objectName: "downloadMSSlot-" + suffix
                                                    // Reserve the same width whether a mirror exists or not.
                                                    implicitWidth: Math.max(80, mirrorMetrics.width + 32, missingMetrics.width + 32)
                                                    implicitHeight: theme.heightSm
                                                    TextMetrics { id: mirrorMetrics; text: sourceName("modelscope") + " ↗"; font.pixelSize: theme.micro; font.weight: Font.Medium }
                                                    TextMetrics { id: missingMetrics; text: downloads.copy.missing_mirror; font.pixelSize: theme.micro }
                                                    Loader {
                                                        anchors.fill: parent
                                                        sourceComponent: mirrorSlot.file.modelscope_url ? mirrorButton : mirrorUnavailable
                                                    }
                                                    Component {
                                                        id: mirrorButton
                                                        FButton { objectName: "downloadMS-" + mirrorSlot.suffix; text: sourceName("modelscope") + " ↗"; flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro; onClicked: backend.link(mirrorSlot.file.modelscope_url) }
                                                    }
                                                    Component {
                                                        id: mirrorUnavailable
                                                        FText { objectName: "downloadMSMissing-" + mirrorSlot.suffix; text: downloads.copy.missing_mirror; color: theme.muted; font.pixelSize: theme.micro; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                    RowLayout {
                        visible: s.download_list.folder.length > 0; Layout.fillWidth: true; spacing: 8
                        FText { objectName: "downloadListNotice"; visible: text.length > 0; text: s.download_list.notice; color: theme.success; Layout.fillWidth: true; font.pixelSize: theme.micro + 1 }
                        FButton { objectName: "openDownloadFolder"; text: downloads.copy.open_folder; flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: backend.openDownloadFolder() }
                    }
                    FText { objectName: "downloadActionNotice"; visible: !!s.action_notice && s.action_notice !== s.busy_reason; text: s.action_notice || ""; color: theme.muted; Layout.fillWidth: true }
                    FText { objectName: "downloadListError"; visible: text.length > 0; text: s.download_list.error; color: theme.danger; Layout.fillWidth: true; wrapMode: Text.WordWrap; font.pixelSize: theme.micro + 1 }
                    // The failure card's own sentence, never the raw error (a traceback's first lines); the card below the dialog has the rest.
                    RowLayout {
                        visible: s.error.length > 0 && !s.download_list.inspection_failed; Layout.fillWidth: true; spacing: 8
                        FText { objectName: "downloadListRawError"; text: (s.failure && (s.failure.detail || s.failure.title)) || t("Couldn’t complete this step", "暂时未能完成"); color: theme.danger; Layout.fillWidth: true; maximumLineCount: 2; elide: Text.ElideRight; font.pixelSize: theme.micro }
                        FButton { objectName: "downloadListFailureDetails"; text: t("Details and report", "详情与提交问题"); flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: modelInfoOpen = false }
                    }
                }
            }
            FText { objectName: "downloadBusyReason"; visible: !s.can_manage && (!s.action_notice || s.action_notice === s.busy_reason); text: s.busy_reason; color: theme.muted; Layout.fillWidth: true }
            GridLayout {
                id: downloadListActions; objectName: "downloadListActions"; Layout.fillWidth: true; Layout.minimumWidth: 0
                columnSpacing: 8; rowSpacing: 8
                // Wide: one row, Close on the left, every label on one line. Narrow, or wherever the row would not
                // hold every label on one line: one full-width column, the actions first and Close last.
                readonly property real rowWidth: closeDownloadList.implicitWidth + (checkDownloadList.visible ? checkDownloadList.implicitWidth : 0)
                    + (useDownloadedFolder.visible ? useDownloadedFolder.implicitWidth : 0) + exportDownloadList.implicitWidth + (actionCount + 1) * columnSpacing
                readonly property bool stacked: win.narrow || rowWidth > parent.width
                readonly property int actionCount: (checkDownloadList.visible ? 1 : 0) + (downloads.scope === "image" ? 1 : 2)
                FButton { id: closeDownloadList; objectName: "closeDownloadList"; Layout.row: downloadListActions.stacked ? 3 : 0; Layout.column: 0; Layout.fillWidth: downloadListActions.stacked; text: downloads.copy.close; flat: true; onClicked: modelInfoOpen = false }
                Item { visible: !downloadListActions.stacked; Layout.row: 0; Layout.column: 1; Layout.fillWidth: true }
                FButton { id: checkDownloadList; objectName: "checkDownloadList"; Layout.row: 0; Layout.column: downloadListActions.stacked ? 0 : 2; Layout.fillWidth: downloadListActions.stacked; visible: downloads.scope !== "image" && (!downloads.available || s.download_list.needs_check); text: downloads.copy.check; enabled: !s.busy; onClicked: backend.prepareDownloadList() }
                FButton { id: useDownloadedFolder; objectName: "useDownloadedFolder"; visible: downloads.scope !== "image"; Layout.row: downloadListActions.stacked ? 1 : 0; Layout.column: downloadListActions.stacked ? 0 : 3; Layout.fillWidth: downloadListActions.stacked; text: downloads.copy.use_folder; enabled: s.can_manage; onClicked: backend.useDownloadedFolder() }
                FButton { id: exportDownloadList; objectName: "exportDownloadList"; Layout.row: downloadListActions.stacked ? 2 : 0; Layout.column: downloadListActions.stacked ? 0 : 4; Layout.fillWidth: downloadListActions.stacked; text: downloads.copy.export; primary: true; enabled: downloads.available && (downloads.scope === "image" || !s.busy); onClicked: backend.exportDownloadList() }
            }
        }
    }

    FPopup {
        id: archivesDialog; objectName: "archivesDialog"
        visible: s.archives_dialog.remind && !updateDialogWanted && !settingsOpen && !releaseNotesOpen && !modelInfoOpen && !closePending && closeChoice === "" && !s.notice
        width: Math.min(480, win.width - 40); closePolicy: Popup.NoAutoClose
        onClosed: archivesExpanded = false
        height: Math.min(archivesContents.implicitHeight + padding * 2 + archivesActions.implicitHeight + archivesFootnote.implicitHeight + 28, win.height - 48)
        contentItem: ColumnLayout {
            spacing: 14
            ScrollView {
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar {}
                id: archivesScroll; Layout.fillWidth: true; Layout.fillHeight: true; clip: true; contentWidth: availableWidth
                ColumnLayout {
                    id: archivesContents; width: archivesScroll.availableWidth - archivesScroll.ScrollBar.vertical.width; spacing: 14
                    FText { objectName: "archivesDialogTitle"; text: s.archives_dialog.title; font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
                    FText {
                        objectName: "archivesDialogText"; color: theme.muted; Layout.fillWidth: true
                        visible: !!s.archives_dialog.body; text: s.archives_dialog.body
                    }
                    FButton { objectName: "archivesFilesToggle"; visible: !s.archives_dialog.retry; text: t("Show these files ({count})", "查看这些文件（{count} 个）", {count: s.archives_dialog.count}) + (archivesExpanded ? "  −" : "  +"); flat: true; leftPadding: 0; onClicked: archivesExpanded = !archivesExpanded }
                    ColumnLayout {
                        objectName: "archivesFileList"; visible: archivesExpanded && !s.archives_dialog.retry; Layout.fillWidth: true; spacing: 12
                        Repeater {
                            model: s.archives_dialog.groups
                            delegate: ColumnLayout {
                                id: archiveGroup
                                required property var modelData
                                required property int index
                                Layout.fillWidth: true; spacing: 8
                                FText {
                                    objectName: "archivesFolder-" + archiveGroup.index; text: archiveGroup.modelData.folder
                                    color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                                    wrapMode: Text.NoWrap; elide: Text.ElideMiddle; maximumLineCount: 1
                                    MouseArea { id: folderHover; anchors.fill: parent; hoverEnabled: true; acceptedButtons: Qt.NoButton }
                                    FToolTip { objectName: "archivesFolderTooltip-" + archiveGroup.index; text: archiveGroup.modelData.folder; visible: folderHover.containsMouse && parent.truncated; delay: 300 }
                                }
                                Repeater {
                                    model: archiveGroup.modelData.files
                                    delegate: RowLayout {
                                        required property var modelData
                                        required property int index
                                        Layout.fillWidth: true; Layout.leftMargin: 12; spacing: 12
                                        FText { objectName: "archivesFile-" + archiveGroup.index + "-" + index; text: modelData.name; Layout.fillWidth: true; font.pixelSize: theme.micro + 1; wrapMode: Text.WrapAnywhere }
                                        FText { objectName: "archivesFileSize-" + archiveGroup.index + "-" + index; text: modelData.size; font.pixelSize: theme.micro + 1 }
                                    }
                                }
                            }
                        }
                    }
                    FText { objectName: "archivesDialogFailure"; visible: s.archives_dialog.retry && !!s.archives_failed; text: s.archives_failed || ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                }
            }
            RowLayout {
                id: archivesActions; Layout.fillWidth: true; spacing: 8
                // As the update dialog: the secondary choice on the left, the primary on the right.
                FButton { objectName: "archivesKeepButton"; text: s.archives_dialog.keep_text; flat: true; enabled: !s.archives_busy; onClicked: backend.action("keep_archives", false) }
                Item { Layout.fillWidth: true }
                FButton { objectName: "archivesDeleteButton"; text: s.archives_dialog.delete_text; primary: true; enabled: s.can_delete_archives; onClicked: backend.action("delete_archives_dialog", false) }
            }
            FText { id: archivesFootnote; objectName: "archivesDialogFootnote"; text: s.archives_dialog.footnote; color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
        }
    }

    FPopup {
        id: updateDialog; visible: updateDialogWanted && !archivesDialog.visible && !s.update.moved
        objectName: "updateDialog"
        width: Math.min(540,win.width-40); closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        // State changes also close it (an update started from the banner or a
        // page, or a task began); only a user dismissal counts as "Later".
        onClosed: { if (!s.busy && (s.update.remind || manualUpdate)) backend.dismissUpdate(); manualUpdate = false }
        onVisibleChanged: if (visible && s.update.engine) backend.wantReleaseMedia()
        height: Math.min(updateContents.implicitHeight + padding*2 + updateActions.implicitHeight + 14 + (updateMedia.visible ? updateMedia.implicitHeight - padding + 6 : 0), win.height-48)
        contentItem: ColumnLayout {
            spacing: 14
            // The update's picture or video on the window's top edge, above what changed.
            FReleaseMedia {
                t: win.t
                id: updateMedia; objectName: "updateDialogMedia"
                Layout.fillWidth: true; Layout.preferredHeight: implicitHeight
                Layout.topMargin: -updateDialog.topPadding; Layout.leftMargin: -updateDialog.leftPadding
                Layout.rightMargin: -updateDialog.rightPadding; Layout.bottomMargin: 6
                media: s.update.candidate ? (s.update.media || {}).candidate || null : s.update.engine ? (s.update.media || {}).current || null : null
                zh: !!s.notes_zh; radius: theme.radiusLg; maxHeight: Math.round(win.height * 0.4)
            }
            ScrollView {
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar {}
            id: updateScroll; Layout.fillWidth: true; Layout.fillHeight: true; clip: true; contentWidth: availableWidth
            ColumnLayout {
            // Clear of the scroll bar's strip whether or not the bar shows, so no line runs under it and the width never
            // depends on the bar.
            id: updateContents; width: updateScroll.availableWidth - updateScroll.ScrollBar.vertical.width
            spacing: 14
            // While it looks and no version is known yet, the line under the title says so: once is enough.
            FText { objectName: "updateActionNotice"; visible: !!s.action_notice && !(s.action_notice_key === "checking_update" && s.update.status === "checking" && !s.update.candidate && !s.update.engine); text: s.action_notice || ""; color: theme.muted; Layout.fillWidth: true }
            RowLayout {
                objectName: "updatePageAddress"; visible: s.action_notice_key === "update_page_failed" && !!(s.update && s.update.release_page); Layout.fillWidth: true; spacing: 8
                FText { text: (s.update && s.update.release_page) || ""; color: theme.text; elide: Text.ElideMiddle; Layout.fillWidth: true }
                FButton { text: t("Copy address", "复制地址"); flat: true; implicitHeight: theme.heightSm; onClicked: backend.copy(s.update.release_page) }
            }
            GridLayout {
                Layout.fillWidth: true; columns: 2; rowSpacing: 14; columnSpacing: 8
                // An update is named by its version in the notes below; the window has no title for it.
                FText { visible: !s.update.candidate; text: s.update.engine ? t("Engine update", "引擎更新") : t("Updates", "更新"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true; Layout.row: 0; Layout.column: 0 }
                FButton { id: updateClose; objectName: "updateCloseButton"; text: "×"; flat: true; implicitWidth: implicitHeight; leftPadding: 0; rightPadding: 0; Layout.row: 0; Layout.column: 1; Layout.alignment: Qt.AlignTop | Qt.AlignRight; Accessible.name: t("Close", "关闭"); onClicked: { manualUpdate = false; backend.dismissUpdate() } }
                FText { objectName: "updateDialogText"; text: updateWithdrawn ? s.update.error : s.update.phase === "waiting" && s.update.waits_for === "download" ? t("Stopping the model download, then updating. What was downloaded is kept, and the download goes on after the update.", "正在停止模型下载，然后更新。已下载的部分会保留，更新后接着下载。") : s.update.phase === "waiting" && s.update.held ? heldUpdateText() : s.update.phase === "waiting" ? t("A video is still generating. FreeVideo restarts and updates as soon as it finishes.", "还有视频正在生成，完成后会自动重启并更新。") : s.update.status === "ready" && s.update.candidate ? t("Downloaded. Restart to finish; models and settings are kept.", "下载完成，重启可完成更新，模型和设置都会保留。") : s.update.candidate && s.update.manual ? t("FreeVideo ", "FreeVideo ") + releaseVersion(s.update.candidate) + t(" is available (current ", " 已发布（当前 ") + releaseVersion(currentRelease) + t("). Download it and replace this version; models and settings are kept.", "）。下载新版后替换当前版本，模型和设置会保留。") : s.update.candidate ? t("FreeVideo ", "FreeVideo ") + releaseVersion(s.update.candidate) + t(" is available (current ", " 已发布（当前 ") + releaseVersion(currentRelease) + t("). Updating keeps your models and settings. FreeVideo restarts after the download; running videos finish first.", "）。更新会保留模型和设置，下载完成后自动重启；正在生成的视频会先完成。") : s.update.engine ? t("This launcher already includes engine ", "启动器已带有新版引擎 ") + releaseVersion(currentRelease) + t(" (installed: ", "（已安装 ") + engineVersion + (s.status === "open" ? t("). Updating takes about a minute, restarts FreeVideo once and keeps your models and settings.", "）。更新约需 1 分钟，会重启一次 FreeVideo，模型和设置都会保留。") : t("). Updating takes about a minute, then FreeVideo starts; models and settings are kept.", "）。更新约需 1 分钟，完成后自动启动，模型和设置都会保留。")) : s.update.status === "current" ? t("You're up to date", "已是最新版本") : s.update.status === "development" ? t("Running from source. Update with Git.", "当前从源码运行，请通过 Git 更新。") : s.update.status === "error" ? t("Could not check for updates.", "暂时无法检查更新。") : t("Checking the latest release…", "正在检查最新版本…"); color: theme.muted; Layout.fillWidth: true
                // Beside the close button when there is no title, its first line level with the ×; under the title otherwise.
                Layout.row: s.update.candidate ? 0 : 1; Layout.column: 0; Layout.columnSpan: s.update.candidate ? 1 : 2
                Layout.alignment: Qt.AlignTop
                Layout.topMargin: s.update.candidate ? Math.max(0, Math.round((updateClose.implicitHeight - contentHeight / Math.max(1, lineCount)) / 2)) : 0 }
            }
            FText { objectName: "updateDialogError"; visible: !!s.update.error && !updateWithdrawn; text: s.update.error || ""; color: theme.danger; Layout.fillWidth: true; font.pixelSize: theme.micro }
            // Under the reason, one row from its left edge; the buttons wrap only when the window is too narrow.
            Flow {
                objectName: "updateFailureActions"; Layout.fillWidth: true; spacing: 8
                visible: s.update.status === "error" && !updateWithdrawn && (!!s.update.release_page || !!s.update.error)
                FButton { objectName: "updateManualDownloadButton"; text: t("Download from the release page ↗", "去发布页手动下载 ↗"); flat: true; visible: s.update.status === "error" && !!s.update.release_page; onClicked: backend.link(s.update.release_page) }
                FButton { objectName: "updateDialogReport"; text: reportOpened(s.update.error, t("Update", "更新")) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.update.error, t("Update", "更新")); flat: true; visible: s.update.status === "error" && !!s.update.error; onClicked: backend.reportProblem(plainText(s.update.error), plainText(t("Update", "更新"))) }
            }
            FMeter { Layout.fillWidth: true; visible: s.update.status === "downloading"; active: true; fraction: s.update.progress && s.update.progress.total ? s.update.progress.done/s.update.progress.total : -1 }
            FText { objectName: "updateNotesLanguage"; visible: notesInEnglish && !!availableRelease && !notesHeld(availableRelease); text: t("The release notes are in English.", "更新说明为英文。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
            FReleaseNotes { t: win.t; words: win.notesOf; objectName: "updateReleaseNotes"; visible: !!availableRelease; Layout.fillWidth: true; room: updateDialog.availableWidth; release: availableRelease; earlier: availableEarlier; zh: !!s.notes_zh; heading: releaseVersion(availableRelease) }
            FButton { text: t("Version & release notes", "版本与更新说明"); flat: true; Layout.maximumWidth: updateContents.width; onClicked: releaseNotesOpen = true }
            }
            }
            FScrollFade { objectName: "updateDialogFade"; view: updateScroll; barWidth: updateScroll.ScrollBar.vertical.width }
            RowLayout {
                id: updateActions; Layout.fillWidth: true
                layoutDirection: updateWithdrawn ? Qt.RightToLeft : Qt.LeftToRight     // nothing left to do: Close is the main key
                FButton { objectName: "updateLaterButton"; text: s.update.candidate || s.update.engine ? t("Later", "稍后更新") : t("Close", "关闭"); flat: !updateWithdrawn; primary: updateWithdrawn; onClicked: { manualUpdate = false; backend.dismissUpdate() } }
                Item { Layout.fillWidth: true }
                FButton { objectName: "updateNowButton"; text: s.update.status === "error" && !updateWithdrawn ? t("Retry update", "重试更新") : s.update.status === "ready" && s.update.candidate ? t("Restart & update", "重启并更新") : s.update.manual && s.update.candidate ? t("Download ↗", "去下载 ↗") : s.update.candidate || s.update.engine ? t("Update now", "立即更新") : t("Check again", "重新检查"); primary: !updateWithdrawn; flat: updateWithdrawn; enabled: ["checking","downloading"].indexOf(s.update.status) < 0 && s.update.phase !== "waiting"; onClicked: { manualUpdate = (!!s.update.candidate || !s.update.engine) && !(s.update.manual && s.update.candidate); backend.update("") } }
            }
        }
    }

    // The licences a consent accepts, one row each, opened from "View licenses"; or the makers of the accelerations, from their page.
    FPopup {
        objectName: "licensesDialog"; visible: licensesOpen; onClosed: { licensesOpen = false; licensesOf = null; licensesAt = "" }
        onOpened: {
            for (let i = 0; licensesAt !== "" && i < licenseRows.count; i++) {
                const paragraph = licenseRows.itemAt(i)
                if (!paragraph || paragraph.row.name !== licensesAt) continue
                paragraph.link.forceActiveFocus()
                const flick = licenseScroll.contentItem
                flick.contentY = Math.max(0, Math.min(paragraph.y, flick.contentHeight - flick.height))
            }
        }
        width: Math.min(520, win.width - 40); closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        height: Math.min(licenseContents.implicitHeight + padding * 2 + 60, win.height - 48)
        contentItem: ColumnLayout {
            spacing: 14
            ScrollView {
                ScrollBar.vertical: FScrollBar { policy: licenseScroll.overflows ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff }
                ScrollBar.horizontal: FScrollBar {}
                id: licenseScroll; objectName: "licensesScroll"; Layout.fillWidth: true; Layout.fillHeight: true; clip: true; contentWidth: availableWidth
                // Shown whenever the list runs past the window, so a row below the last divider is not missed.
                readonly property bool overflows: height > 0 && licenseContents.implicitHeight > height
                ColumnLayout {
                    // Clear of the scroll bar, so it never covers a link.
                    id: licenseContents; width: licenseScroll.availableWidth - (licenseScroll.overflows ? 14 : 0); spacing: 12
                    FText { objectName: "licensesTitle"; text: licensesOf ? t("Authors and licenses", "作者和许可证") : t("Licenses", "许可证"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true; Layout.bottomMargin: 4 }
                    Repeater {
                        id: licenseRows
                        readonly property var rows: licensesOf || s.licenses || []
                        // Indexed, so a status refresh with an equal list keeps the rows (and their hover).
                        model: rows.length
                        delegate: ColumnLayout {
                            required property int index
                            readonly property var row: licenseRows.rows[index] || ({})
                            readonly property alias link: licenseLink
                            // A maker has one licence, or its own and that of the model its LoRA was made from.
                            readonly property var under: (row.licenses || []).map(function(pair) { return t.apply(null, pair) })
                            objectName: "license-" + (row.key || row.name || index)
                            Layout.fillWidth: true; spacing: 12
                            FDivider { visible: index > 0 }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { id: licenseName; text: row.name || ""; font.pixelSize: theme.body - 1; font.weight: Font.DemiBold; Layout.fillWidth: true }
                                    FText { objectName: "licenseOrigin"; visible: !!row.origins; text: (row.origins || []).join("\n"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                    FText { objectName: "licenseName"; text: under.length > 1 ? t("{a} and {b}", "{a}、{b}", {a: under[0], b: under[1]}) : under[0] || row.license || ""; color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                    FText { objectName: "licenseTerms"; visible: !!row.terms; text: row.terms || ""; color: theme.muted; font.pixelSize: theme.micro - 1; Layout.fillWidth: true; Layout.topMargin: 2 }
                                }
                                FButton {
                                    id: licenseLink
                                    objectName: "licenseLink"; link: true; flat: true
                                    text: row.licenses ? t("View original ↗", "查看原文 ↗") : t("View ↗", "查看 ↗")
                                    Accessible.name: t("View ", "查看 ") + (row.name || "")
                                    implicitHeight: theme.heightSm - 2; leftPadding: 8; rightPadding: 8
                                    implicitWidth: contentItem.implicitWidth + leftPadding + rightPadding; Layout.rightMargin: -8
                                    // Level with the component's name, however many lines follow it.
                                    Layout.alignment: Qt.AlignTop
                                    Layout.topMargin: Math.round((licenseName.implicitHeight / Math.max(1, licenseName.lineCount) - implicitHeight) / 2)
                                    font.pixelSize: theme.micro + 1; onClicked: backend.link(row.url)
                                    onActiveFocusChanged: {
                                        if (activeFocus) {
                                            const flick = licenseScroll.contentItem
                                            const top = mapToItem(flick.contentItem, 0, 0).y
                                            let y = flick.contentY
                                            if (top < y) y = top
                                            else if (top + height > y + flick.height) y = top + height - flick.height
                                            else return
                                            flick.contentY = Math.max(0, Math.min(y, flick.contentHeight - flick.height))
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                FButton { objectName: "closeLicensesButton"; text: t("Close", "关闭"); onClicked: licensesOpen = false }
            }
        }
    }

    FPopup {
        id: releaseNotesPopup
        objectName: "releaseNotesDialog"; visible: releaseNotesOpen; onClosed: releaseNotesOpen = false
        // The newest version's picture or video comes when its notes are opened.
        onVisibleChanged: if (visible) backend.wantReleaseMedia()
        width: Math.min(560, win.width - 40)
        height: Math.min(releaseContents.implicitHeight + padding * 2 + 60 + (releaseMedia.visible ? releaseMedia.implicitHeight - padding + 6 : 0), win.height - 48)
        contentItem: ColumnLayout {
            spacing: 14
            // On the window's top edge, as wide as the window: the update's media, else the current version's.
            FReleaseMedia {
                t: win.t
                id: releaseMedia; objectName: "releaseNotesMedia"
                Layout.fillWidth: true; Layout.preferredHeight: implicitHeight
                Layout.topMargin: -releaseNotesPopup.topPadding; Layout.leftMargin: -releaseNotesPopup.leftPadding
                Layout.rightMargin: -releaseNotesPopup.rightPadding; Layout.bottomMargin: 6
                media: s.update.candidate ? (s.update.media || {}).candidate || null : (s.update.media || {}).current || null
                zh: !!s.notes_zh; radius: theme.radiusLg; maxHeight: Math.round(win.height * 0.4)
            }
            ScrollView {
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar {}
                Layout.fillWidth: true; Layout.fillHeight: true
                id: releaseScroll; clip: true; contentWidth: availableWidth
                ColumnLayout {
                    id: releaseContents; width: releaseScroll.availableWidth - releaseScroll.ScrollBar.vertical.width; spacing: 18
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 4
                        FText { text: t("Version & release notes", "版本与更新说明"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
                        FText { objectName: "releaseNotesLanguage"; visible: notesInEnglish && !(notesHeld(currentRelease) && (!s.update.candidate || notesHeld(s.update.candidate))); text: t("The release notes are in English.", "更新说明为英文。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                    }
                    FReleaseNotes { t: win.t; words: win.notesOf; visible: !!s.update.candidate; Layout.fillWidth: true; room: releaseNotesPopup.availableWidth; release: s.update.candidate; earlier: s.update.candidate_earlier || []; zh: !!s.notes_zh; heading: releaseVersion(s.update.candidate) }
                    FDivider { visible: !!s.update.candidate }
                    FReleaseNotes { t: win.t; words: win.notesOf; objectName: "currentReleaseNotes"; Layout.fillWidth: true; room: releaseNotesPopup.availableWidth; release: currentRelease; zh: !!s.notes_zh; heading: (separateVersions ? t("Launcher", "启动器") : t("Current version", "当前版本")) + " · " + releaseVersion(currentRelease) }
                    FText { objectName: "engineReleaseInfo"; visible: !!engineRelease.product_version || !!engineBuild
                            text: !engineRelease.product_version ? t("Engine in use: build {build}", "正在使用的引擎：构建号 {build}", {build: engineBuild})
                                  : engineBuild ? t("Engine in use: {version} (build {build})", "正在使用的引擎：{version}（构建号 {build}）", {version: engineVersion, build: engineBuild})
                                  : t("Engine in use: {version}", "正在使用的引擎：{version}", {version: engineVersion})
                            color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                }
            }
            FScrollFade { objectName: "releaseNotesFade"; view: releaseScroll; barWidth: releaseScroll.ScrollBar.vertical.width }
            FButton { objectName: "closeReleaseNotesButton"; text: t("Close", "关闭"); onClicked: releaseNotesOpen = false }
        }
    }

    FPopup {
        id: reportPreview; objectName: "reportPreview"
        readonly property bool narrow: availableWidth < 640
        width: Math.min(920, win.width - 32); height: Math.min(640, win.height - 32); closePolicy: Popup.CloseOnEscape
        padding: win.width < 600 ? 16 : 28
        onOpened: followReport()
        onClosed: backend.discardReport()
        contentItem: ColumnLayout {
            spacing: 12
            FText { text: t("Report contents", "报告内容"); font.pixelSize: theme.section; font.weight: Font.DemiBold; Layout.fillWidth: true }
            FText {
                objectName: "reportPreviewNote"; Layout.fillWidth: true; color: theme.muted
                text: t("The saved report is exactly what you see here. FreeVideo does not send it anywhere by itself.",
                        "保存的报告与这里看到的完全一致。FreeVideo 不会自动发送它。")
            }
            Item {
                Layout.fillWidth: true; Layout.fillHeight: true
                visible: !reportFiles.length
                FText {
                    objectName: "reportPreparing"; anchors.centerIn: parent; width: parent.width; color: theme.muted
                    horizontalAlignment: Text.AlignHCenter
                    text: t("Preparing the report… {count} files added", "正在整理报告…已加入 {count} 个文件", {count: s.report.files || 0})
                }
            }
            RowLayout {
                Layout.fillWidth: true; Layout.fillHeight: true; spacing: 12
                visible: reportFiles.length > 0
                ColumnLayout {
                    visible: !reportPreview.narrow || !reportReading
                    Layout.fillHeight: true; Layout.fillWidth: reportPreview.narrow
                    Layout.preferredWidth: reportPreview.narrow ? -1 : 240; Layout.maximumWidth: reportPreview.narrow ? Number.POSITIVE_INFINITY : 240
                    spacing: 6
                    FText {
                        objectName: "reportCount"; Layout.fillWidth: true; color: theme.muted; font.pixelSize: theme.micro
                        readonly property real total: reportFiles.reduce(function(sum, row) { return sum + row.size }, 0)
                        text: reportFiles.length === 1 ? t("1 file · {size}", "1 个文件 · {size}", {size: fileSize(total)})
                                                       : t("{count} files · {size}", "{count} 个文件 · {size}", {count: reportFiles.length, size: fileSize(total)})
                    }
                    Rectangle {
                        Layout.fillWidth: true; Layout.fillHeight: true
                        radius: theme.radiusSm; color: theme.bg; border.color: reportList.activeFocus ? theme.accentDim : theme.border
                        ListView {
                            id: reportList; objectName: "reportList"
                            anchors.fill: parent; anchors.margins: 4; clip: true; boundsBehavior: Flickable.StopAtBounds
                            ScrollBar.vertical: FScrollBar {}
                            model: reportFiles
                            currentIndex: reportIndex
                            activeFocusOnTab: true; keyNavigationEnabled: false
                            // The chosen file stays in sight when the keys move past an edge.
                            highlightFollowsCurrentItem: false
                            onCurrentIndexChanged: if (currentIndex >= 0) positionViewAtIndex(currentIndex, ListView.Contain)
                            Keys.onUpPressed: showReportFile(reportIndex - 1)
                            Keys.onDownPressed: showReportFile(reportIndex + 1)
                            Keys.onReturnPressed: reportReading = true
                            delegate: Column {
                                id: reportRow
                                required property var modelData
                                required property int index
                                width: ListView.view.width
                                FText {
                                    visible: !reportRow.modelData.record && reportRow.modelData.folder !== ""
                                             && (reportRow.index === 0 || reportFiles[reportRow.index - 1].record
                                                 || reportFiles[reportRow.index - 1].folder !== reportRow.modelData.folder)
                                    width: parent.width; leftPadding: 8; topPadding: 8; bottomPadding: 2
                                    color: theme.muted; font.pixelSize: theme.micro; elide: Text.ElideMiddle; wrapMode: Text.NoWrap
                                    text: reportRow.modelData.folder + "/"
                                }
                                Rectangle {
                                    objectName: "reportRow-" + reportRow.modelData.name
                                    width: parent.width; height: rowText.implicitHeight + 10; radius: theme.radiusSm - 2
                                    color: reportRow.index === reportIndex && !reportPreview.narrow ? theme.accentSubtle : rowMouse.containsMouse ? theme.hover : "transparent"
                                    RowLayout {
                                        id: rowText
                                        anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                        anchors.leftMargin: 8; anchors.rightMargin: 10; spacing: 8
                                        ColumnLayout {
                                            Layout.fillWidth: true; spacing: 0
                                            FText {
                                                Layout.fillWidth: true; elide: Text.ElideMiddle; wrapMode: Text.NoWrap; font.pixelSize: theme.micro + 1
                                                text: reportRow.modelData.record ? t("Recent generations", "最近的生成记录") : reportRow.modelData.label
                                            }
                                            FText {
                                                visible: reportRow.modelData.record; Layout.fillWidth: true; elide: Text.ElideMiddle; wrapMode: Text.NoWrap
                                                color: theme.muted; font.pixelSize: theme.micro; text: reportRow.modelData.name
                                            }
                                        }
                                        Text { text: fileSize(reportRow.modelData.size); color: theme.muted; font.family: theme.mono; font.pixelSize: theme.micro }
                                    }
                                    MouseArea {
                                        id: rowMouse; anchors.fill: parent; hoverEnabled: true
                                        onClicked: { reportList.forceActiveFocus(); showReportFile(reportRow.index); reportReading = true }
                                    }
                                }
                            }
                        }
                    }
                }
                ColumnLayout {
                    visible: !reportPreview.narrow || reportReading
                    Layout.fillWidth: true; Layout.fillHeight: true; spacing: 6
                    readonly property var file: reportIndex >= 0 && reportIndex < reportFiles.length ? reportFiles[reportIndex] : null
                    id: reportPane
                    FButton {
                        objectName: "reportBack"; visible: reportPreview.narrow; flat: true; flushLeft: true
                        implicitHeight: theme.heightSm; text: t("← Files", "← 文件列表")
                        onClicked: reportReading = false
                    }
                    FText {
                        visible: reportPane.file !== null && !(reportPane.file.record && reportShown.summary.length)
                        Layout.fillWidth: true; color: theme.muted; font.pixelSize: theme.micro; elide: Text.ElideMiddle; wrapMode: Text.NoWrap
                        text: reportPane.file ? reportPane.file.name : ""
                    }
                    FSegmented {
                        objectName: "reportViews"; compact: true
                        visible: reportShown.summary.length > 0
                        Layout.fillWidth: true; Layout.maximumWidth: 240
                        current: reportView; onPicked: function(value) { reportView = value }
                        options: [{value: "summary", label: t("Summary", "摘要")}, {value: "full", label: t("Full text", "全文")}]
                    }
                    Rectangle {
                        objectName: "reportPreviewBox"; Layout.fillWidth: true; Layout.fillHeight: true
                        radius: theme.radiusSm; color: theme.bg; border.color: theme.border
                        FText {
                            objectName: "reportNotText"
                            visible: !reportShown.text; anchors.centerIn: parent; width: parent.width - 24
                            horizontalAlignment: Text.AlignHCenter; color: theme.muted
                            text: t("This file is not text and cannot be shown here ({size}).", "这个文件不是文字，无法在这里显示（{size}）。",
                                    {size: reportPane.file ? fileSize(reportPane.file.size) : ""})
                        }
                        ListView {
                            objectName: "reportSummary"
                            visible: reportShown.summary.length > 0 && reportView === "summary"
                            anchors.fill: parent; anchors.margins: 10; clip: true; spacing: 14; boundsBehavior: Flickable.StopAtBounds
                            ScrollBar.vertical: FScrollBar {}
                            model: reportShown.summary
                            header: FText {
                                width: ListView.view.width; bottomPadding: 14; color: theme.muted; font.pixelSize: theme.micro
                                text: t("This summary is made from the full text. The report contains the full text.", "摘要由全文整理而来，报告里保存的是全文。")
                            }
                            delegate: FText {
                                required property string modelData
                                width: ListView.view.width - 10; textFormat: Text.PlainText; font.pixelSize: theme.micro + 1
                                text: modelData
                            }
                        }
                        ListView {
                            id: reportLines; objectName: "reportPreviewText"
                            visible: reportShown.text && !(reportShown.summary.length > 0 && reportView === "summary")
                            anchors.fill: parent; anchors.margins: 8; clip: true; boundsBehavior: Flickable.StopAtBounds
                            ScrollBar.vertical: FScrollBar {}
                            model: reportShown.lines
                            delegate: Text {
                                required property string modelData
                                width: ListView.view.width - 10; textFormat: Text.PlainText; wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                                text: modelData; color: theme.muted; font.family: theme.mono; font.pixelSize: theme.micro
                            }
                        }
                    }
                }
            }
            FText {
                objectName: "reportSaveError"; Layout.fillWidth: true; color: theme.danger
                visible: reportFiles.length > 0 && s.report.status === "error"
                text: t("Export failed: {error}", "导出失败：{error}", {error: s.report.error || ""})
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                Item { Layout.fillWidth: true }
                FButton { objectName: "reportPreviewCancel"; text: t("Cancel", "取消"); flat: true; onClicked: reportPreview.close() }
                FButton {
                    objectName: "reportPreviewSave"; text: t("Save report", "保存报告"); primary: true
                    enabled: reportFiles.length > 0
                    Keys.onReturnPressed: clicked()
                    Keys.onEnterPressed: clicked()
                    onClicked: { backend.saveReport(); if (s.report.status === "complete") reportPreview.close() }
                }
            }
        }
    }
    FDialog {
        objectName: "lanProgramsConfirmation"; visible: lanProgramsReplacing
        title: t("Replace the connection key?", "更换连接密钥？")
        text: t("The old key stops working at once, and tasks still waiting are canceled. Programs that use the old key need the new one to go on.", "原来的密钥会立即失效，还在排队的任务会取消。使用旧密钥的程序，要填入新的密钥才能继续使用。")
        acceptText: t("Replace", "更换"); rejectText: t("Cancel", "取消")
        onAccepted: { lanProgramsReplacing = false; backend.lanPrograms("replace") }
        onRejected: lanProgramsReplacing = false
    }
    FDialog {
        objectName: "cleanupConfirmation"; visible: cleanupConfirm
        title: t("Clean download cache?", "清理下载缓存？")
        text: t("About {size} will be freed. Future repairs may need to download these installation files again.", "将释放约 {size}。以后修复环境时，可能需要重新下载这些安装文件。",
                           {size: bytes(s.cleanup.bytes || 0)})
        acceptText: t("Clean", "清理"); rejectText: t("Cancel", "取消")
        onAccepted: { cleanupConfirm = false; backend.cleanupDownloads(true) }
        onRejected: cleanupConfirm = false
    }
    FDialog {
        objectName: "releaseConfirmation"; visible: releaseConfirm
        title: oldModelOnly ? t("Remove the old model?", "删除旧模型？") : t("Remove unused model files?", "删除没在使用的模型文件？")
        text: unusedBeside ? unusedModelText() : (oldModelOnly ? t("Removes the old model files FreeVideo no longer uses, about ", "将删除不再使用的旧模型文件，释放约 ")
                                                 : t("The model files FreeVideo does not use are removed, about ", "将删除 FreeVideo 没在使用的模型文件，释放约 ")) + bytes(upgrade.release_bytes || 0)
              + (oldModelOnly ? t(". The model in use, your videos and settings are not touched.", "。现在用的模型、视频和设置都不受影响。")
                                                   : t(". The model in use, your videos and settings are not touched.", "。正在使用的模型、视频和设置都不受影响。"))
        acceptText: t("Remove", "删除"); rejectText: t("Cancel", "取消"); destructive: true
        onAccepted: { releaseConfirm = false; backend.upgradeModel() }
        onRejected: releaseConfirm = false
    }
    FDialog {
        objectName: "closePendingDialog"; visible: closePending
        title: t("Pause and close?", "暂停并退出？")
        text: t("The current task will stop. Downloaded files and installation progress are kept, so you can continue next time.", "会停止当前任务，已下载文件和安装进度会保留，下次可以继续。")
        acceptText: t("Pause and close", "暂停并退出"); rejectText: t("Keep working", "继续处理"); destructive: true
        onAccepted: { closePending = false; exitAfterQuestions() }
        onRejected: closePending = false
    }
    FDialog {
        objectName: "appMovedDialog"; visible: !!s.update.moved
        title: t("Update", "更新")
        text: t("FreeVideo has been moved. Quit and open it again, then update.", "FreeVideo 已移到其他位置。请退出后重新打开，再更新。")
        acceptText: t("Quit", "退出"); rejectText: t("Cancel", "取消")
        onAccepted: { backend.action("app_moved_seen", false); askExit() }
        onRejected: backend.action("app_moved_seen", false)
    }
    FDialog {
        objectName: "stopEngineDialog"; visible: !!stopAsk
        title: stopAsk && stopAsk.again ? t("Restart FreeVideo?", "重新启动 FreeVideo？") : t("Stop FreeVideo?", "停止 FreeVideo？")
        text: stopQuestion(stopAsk)
        acceptText: stopAsk && stopAsk.again ? t("Restart", "重新启动") : t("Stop", "停止"); rejectText: t("Cancel", "取消"); destructive: true
        onAccepted: { var again = stopAsk.again; stopAsk = null; backend.action(again ? "restart-engine" : "stop-engine", false) }
        onRejected: stopAsk = null
    }
    FDialog {
        objectName: "closeChoiceDialog"; visible: closeChoice !== ""
        title: t("Close FreeVideo?", "关闭 FreeVideo？")
        text: closeQuestion() + (closeDownloading ? (uiLanguage.indexOf("zh") === 0 ? "" : " ") + t("The model keeps downloading in the background; you can stop it after opening FreeVideo again.", "模型会在后台继续下载，再次打开后可以停止。") : "")
        function closeQuestion() {
            return closeChoice === "unfinished" ? unfinishedCloseQuestion(closeWaiting)
              : closeChoice === "paused" ? pausedCloseQuestion(closeWaiting, closePlace)
              : closeChoice === "generating"
              ? (closePlace === "menubar" ? t("A video is being generated. Exit stops FreeVideo and this generation. In the background, the generation continues, and this window can be reopened from the menu bar icon.",
                  "正在生成视频。退出会停止 FreeVideo 和这次生成；后台运行时生成会继续，可从菜单栏图标重新打开此窗口。")
                : closePlace === "taskbar" ? t("A video is being generated. Exit stops FreeVideo and this generation. In the background, the generation continues, and this window can be reopened from the taskbar.",
                  "正在生成视频。退出会停止 FreeVideo 和这次生成；后台运行时生成会继续，可从任务栏重新打开此窗口。")
                : t("A video is being generated. Exit stops FreeVideo and this generation. In the background, the generation continues, and this window can be reopened from the tray icon.",
                  "正在生成视频。退出会停止 FreeVideo 和这次生成；后台运行时生成会继续，可从托盘图标重新打开此窗口。"))
              : closeChoice === "unknown"
              ? (closePlace === "menubar" ? t("FreeVideo could not check whether a video is being generated. Exit stops FreeVideo and any generation in progress. In the background, FreeVideo keeps running, and this window can be reopened from the menu bar icon.",
                  "未能确认是否有视频正在生成。退出会停止 FreeVideo 和可能正在进行的生成；后台运行时 FreeVideo 继续运行，可从菜单栏图标重新打开此窗口。")
                : closePlace === "taskbar" ? t("FreeVideo could not check whether a video is being generated. Exit stops FreeVideo and any generation in progress. In the background, FreeVideo keeps running, and this window can be reopened from the taskbar.",
                  "未能确认是否有视频正在生成。退出会停止 FreeVideo 和可能正在进行的生成；后台运行时 FreeVideo 继续运行，可从任务栏重新打开此窗口。")
                : t("FreeVideo could not check whether a video is being generated. Exit stops FreeVideo and any generation in progress. In the background, FreeVideo keeps running, and this window can be reopened from the tray icon.",
                  "未能确认是否有视频正在生成。退出会停止 FreeVideo 和可能正在进行的生成；后台运行时 FreeVideo 继续运行，可从托盘图标重新打开此窗口。"))
              : (closePlace === "menubar" ? t("Exit stops FreeVideo. In the background, FreeVideo keeps running, and this window can be reopened from the menu bar icon.",
                  "退出会停止 FreeVideo。后台运行时 FreeVideo 继续运行，可从菜单栏图标重新打开此窗口。")
                : closePlace === "taskbar" ? t("Exit stops FreeVideo. In the background, FreeVideo keeps running, and this window can be reopened from the taskbar.",
                  "退出会停止 FreeVideo。后台运行时 FreeVideo 继续运行，可从任务栏重新打开此窗口。")
                : t("Exit stops FreeVideo. In the background, FreeVideo keeps running, and this window can be reopened from the tray icon.",
                  "退出会停止 FreeVideo。后台运行时 FreeVideo 继续运行，可从托盘图标重新打开此窗口。"))
        }
        acceptText: t("Run in background", "后台运行"); altText: t("Exit", "退出"); rejectText: t("Cancel", "取消"); defaultFocus: true
        onAccepted: { closeChoice = ""; backend.runInBackground() }
        onAlternative: { closeChoice = ""; backend.close() }
        onRejected: closeChoice = ""
    }
    FDialog {
        visible: !!s.notice
        title: t("Compatibility settings", "兼容性设置")
        text: s.notice || ""
        acceptText: t("OK", "知道了")
        onAccepted: backend.dismissNotice()
    }
}
