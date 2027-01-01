import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

ApplicationWindow {
    id: win
    property alias lanAccess: settings.lanAccess
    property alias settingsScroll: settings.settingsScroll
    property alias modelsImportFailure: modelsPane.modelsImportFailure
    property alias modelsImportLine: modelsPane.modelsImportLine
    property alias modelsImportNotice: modelsPane.modelsImportNotice
    property alias modelsScroll: modelsPane.modelsScroll
    property alias engineUpdate: launcherPage.engineUpdate
    property alias downloadModelsChoice: setupModels.downloadModelsChoice
    property alias offlineImportCard: setupModels.offlineImportCard
    property alias offlineImportLine: setupModels.offlineImportLine
    property alias offlineImportNotice: setupModels.offlineImportNotice
    property alias useFoldersChoice: setupModels.useFoldersChoice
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
        if (!m || m.bytes <= 0 && !modelStopped(m)) return ""
        if (m.said) return m.said
        if (m.moves) return movesWords(m)
        if (m.state === "installed") return t("{size} on disk", "占用 {size}", {size: gb(m.bytes)})
        if (m.state === "downloading") return gb(m.done) + " / " + gb(m.bytes)
        if (modelStopped(m)) return m.failure
        if (m.state === "paused") return t("Paused", "已暂停") + " · " + gb(m.done) + " / " + gb(m.bytes)
        return gb(m.need > 0 ? m.need : m.bytes)     // what Install fetches
    }
    // Its download ended without it: the row says why, and its key tries again, by the word the reason names it with.
    function movesWords(m) { return t("Moving · {a} / {b} GB", "正在移动 · {a} / {b} GB", {a: gbNumber(m.moves.done), b: gbNumber(m.moves.bytes)}) }
    // What a model that is not where it should be asks for: said in red where something did not work, and quieter where a disk is missing.
    function saidInk(m) { return !m || !m.said ? "" : m.gone ? theme.warning : theme.danger }
    function modelStopped(m) { return !!m && (m.state === "missing" || m.state === "paused") && m.waiting !== true && !!m.failure }
    function modelStart(m) { return m && m.said_key ? m.said_key === "tidy" ? t("Delete", "删除") : t("Retry", "重试") : modelStopped(m) ? m.key === "prompt" ? t("Resume", "继续") : t("Retry", "重试") : m && m.state === "paused" ? t("Resume", "继续") : t("Install", "安装") }
    // The video model of an installation set up with the environment alone: its size comes from the plan, which the installation page shows.
    function modelStarts(m) { return !!m && m.can_act !== false && (m.bytes > 0 || m.key === "video" || m.state === "paused") }
    function startModel(m) { if (m.places === true && m.begun !== true && !m.said && m.state === "missing") { placeDialog.show(m, false); return }
        var queues = m.queues === true, key = m.key; backend.modelAction(key, "install"); if (key === "video" && !queues) { modelOpen = ""; pane = "page" } }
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
    readonly property bool dialogShown: adalnDialog.visible || modelDialog.visible || placeDialog.visible || archivesDialog.visible || updateDialog.visible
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
    property var licensesOf: null       // the makers of accelerations or the licences of one model, where the window was asked for those; else what a consent accepts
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
    function gbNumber(n) { return (n / 1e9).toFixed(n >= 99.95e9 ? 0 : 1) }
    function gb(n) { return n >= 1e9 ? gbNumber(n) + "\u00a0GB" : Math.max(1, Math.round(n / 1e6)) + "\u00a0MB" }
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
        if (s.failure && s.failure.fix) return backend.folderFix === "asking" ? t("Waiting…", "正在等待…") : backend.folderFix === "restoring" ? t("Restoring…", "正在恢复…") : t("Fix and retry", "修复并重试")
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
                // Names that do not fit beside the language key: the current step alone keeps its own.
                TextMetrics { id: stepWords; font.pixelSize: theme.micro + 1; font.weight: Font.DemiBold; text: win.stepNames.join("") }
                readonly property bool crowded: win.narrow || stepWords.advanceWidth + win.stepNames.length * 28 + (win.stepNames.length - 1) * (win.compact ? 30 : 56) > headerTools.x - 36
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
                            FText { visible: !steps.crowded || index === win.step; anchors.verticalCenter: parent.verticalCenter; text: modelData; font.pixelSize: theme.micro + 1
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

                FailureCard { id: failureCard }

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

                SetupModels { id: setupModels }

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

                LauncherPage { id: launcherPage }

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
                    objectName: win.narrow ? "" : "primaryButton"; visible: !noRetryCard && !low; primary: !s.repair_offered && !(s.retry_kind === "launch" && engineUpdate.visible) && !manualFailure && !restoreAsked && !crowdedFolderCard && !deviceCheck; implicitWidth: Math.max(160, contentItem.implicitWidth+40); implicitHeight: theme.heightLg; waiting: !!s.setup_job_wait || !!backend.folderFix
                    text: s.setup_pending ? s.setup_wait_text : s.stopping ? t("Stopping…", "正在停止…") : s.busy ? t("Working…", "正在处理…") : primaryText()
                    enabled: !s.busy && !s.setup_pending && !needsRuntime && !s.location_problem && !noInternet && !backend.folderFix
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
                    singleLine: !s.setup_job_wait; waiting: !!s.setup_job_wait || !!backend.folderFix
                    implicitWidth: Math.max(120, contentItem.implicitWidth + leftPadding + rightPadding); implicitHeight: s.setup_job_wait ? Math.max(theme.heightLg, contentItem.implicitHeight + 18) : theme.heightLg
                    width: Math.min(implicitWidth, Math.max(0, narrowActions.width - (narrowActions.twoRows ? 0 :
                        (backButton.visible ? backButton.width + 8 : 0) + (pauseButton.visible ? pauseButton.width + 8 : 0) +
                        (launchInstalled.visible ? launchInstalled.width + 8 : 0))))
                    text: s.setup_pending ? keepTogether(s.setup_wait_text) : s.stopping ? t("Stopping…", "正在停止…") : s.busy ? t("Working…", "正在处理…") : primaryText()
                    enabled: !s.busy && !s.setup_pending && !needsRuntime && !s.location_problem && !noInternet && !backend.folderFix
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
        // The folder a model is installed in, or moved to: its path, the system's own window to choose one, and a line only where it cannot be.
        id: placeDialog; objectName: "placeDialog"
        property string key: ""
        property string name: ""
        property bool moves: false
        property int asked: 0               // the newest question; an answer to an earlier one is not taken
        property bool answered: false
        property var said: ({})
        function show(m, move) { key = m.key; name = m.name; moves = move; said = {}; field.text = m.begun || move ? m.place || "" : ""; wait.typed = false; open(); ask(null) }
        function ask(path) { wait.stop(); answered = false; asked += 1; backend.askPlace(asked, key, path) }
        function go() { if (!useKey.enabled) return; var at = field.text; close(); backend.installModelAt(key, at) }
        width: Math.min(520, win.width - 40)
        Connections {
            target: backend
            function onPlaceSaid(asked, said) {
                if (asked !== placeDialog.asked || !placeDialog.visible) return
                placeDialog.said = said; placeDialog.answered = !!said.path
                if (said.path && !wait.typed) field.text = said.path
            }
        }
        Timer { id: wait; property bool typed: false; interval: 300; onTriggered: { placeDialog.ask(field.text) } }
        onOpened: if (!wait.typed) useKey.forceActiveFocus()
        contentItem: ColumnLayout {
            spacing: 8
            FText { objectName: "placeTitle"; text: placeDialog.moves ? t("Move {name}", "移动 {name}", {name: placeDialog.name}) : t("Install {name}", "安装 {name}", {name: placeDialog.name}); font.pixelSize: theme.section; font.weight: Font.DemiBold; Layout.fillWidth: true; Layout.bottomMargin: 12 }
            FText { id: placeLabel; text: t("Install location", "安装位置"); color: theme.muted; font.pixelSize: 13; Layout.fillWidth: true }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                FField { id: field; objectName: "placeField"; Layout.fillWidth: true; Layout.preferredHeight: 40; implicitHeight: 40; Accessible.name: placeLabel.text
                         onTextEdited: { wait.typed = true; placeDialog.asked += 1; placeDialog.answered = false; wait.restart() }
                         onAccepted: placeDialog.go() }
                FButton { id: browseKey; objectName: "placeBrowse"; text: t("Browse…", "浏览…"); singleLine: true; leftPadding: 12; rightPadding: 12; Layout.preferredHeight: 40; Layout.preferredWidth: placeDialog.keyWidth
                          onClicked: { var path = backend.chooseFolder(field.text); if (path) { wait.typed = false; field.text = path; placeDialog.ask(path) } } }
            }
            FText { objectName: "placeLine"; visible: text !== ""; text: placeDialog.said.line || ""; color: theme.danger; font.pixelSize: 13; Layout.fillWidth: true; wrapMode: Text.WordWrap }
            RowLayout {
                Layout.fillWidth: true; Layout.topMargin: 16; spacing: 8
                Item { Layout.fillWidth: true }
                FButton { objectName: "placeCancel"; text: t("Cancel", "取消"); flat: true; singleLine: true; Layout.preferredHeight: 36; onClicked: placeDialog.close() }
                FButton { id: useKey; objectName: "placeUse"; primary: true; singleLine: true; leftPadding: 12; rightPadding: 12; Layout.preferredHeight: 36; Layout.preferredWidth: placeDialog.keyWidth
                          text: placeDialog.moves ? t("Move", "移动") : t("Install", "安装")
                          enabled: placeDialog.answered && placeDialog.said.can === true && !(placeDialog.moves && placeDialog.said.here === true)
                          Keys.onReturnPressed: placeDialog.go(); Keys.onEnterPressed: placeDialog.go(); onClicked: placeDialog.go() }
            }
        }
        readonly property real keyWidth: Math.ceil(Math.max(88, browseKey.contentItem.implicitWidth + 24, useKey.contentItem.implicitWidth + 24))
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

    ModelsPane { id: modelsPane }

    SettingsPage { id: settings }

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

    ModelDialog { id: modelDialog }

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

    UpdateDialog { id: updateDialog }

    // The licences a consent accepts, one row each, opened from "View licenses"; or the makers of the accelerations, or the licences of one
    // model, from their pages.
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
                    FText { objectName: "licensesTitle"; text: licensesOf && licensesOf.length && licensesOf[0].licenses ? t("Authors and licenses", "作者和许可证") : t("Licenses", "许可证"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true; Layout.bottomMargin: 4 }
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

    ReportPreview { id: reportPreview }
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
