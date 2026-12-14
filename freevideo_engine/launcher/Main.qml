import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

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
    onActiveChanged: if (active) backend.followSavedLanguage()
    readonly property var downloads: backend.downloadList
    // Keep expansion by family across language changes and new checked lists.
    property var downloadExpanded: ({})
    Connections { target: backend; function onChanged() { win.s = backend.state } }
    property bool settingsOpen: false
    // Any dialog open: a hover tip of the page behind it is closed (the pointer stays on its control under the shade).
    readonly property bool dialogShown: adalnDialog.visible || settings.visible || modelDialog.visible || archivesDialog.visible || updateDialog.visible
        || releaseNotesPopup.visible || diskDialogOpen || licensesOpen || cleanupConfirm || releaseConfirm || closePending || closeChoice !== "" || !!stopAsk || !!s.notice
    property bool terminalOpen: false
    property bool lanPasswordEditing: false
    function firstLanLink() { return s.access_links && s.access_links.length ? s.access_links[0] : "" }
    property bool lanPasswordShown: false
    property bool confirmArchives: false  // the in-place "delete the imported ZIPs?" step
    property bool archivesExpanded: false
    property string settingsTab: "downloads"
    property string modelInfo: "video"
    property bool modelInfoOpen: false
    property bool closePending: false
    // What closing asks about the ComfyUI this launcher started: "running", "generating", or "unknown" (its queue
    // could not be read); "" is no question.
    property string closeChoice: ""
    property string closePlace: "tray"
    property var stopAsk: null
    property bool cleanupConfirm: false
    property bool releaseConfirm: false
    property bool accepted: false
    property bool manualUpdate: false
    readonly property bool updateDialogWanted: !s.busy && (s.update.remind || manualUpdate)
    property bool releaseNotesOpen: false
    property bool licensesOpen: false
    property string previousStatus: ""
    property bool previousJobWait: false
    property string previousReview: ""
    property bool compact: width < 1000
    property bool narrow: width < 640
    property bool shortWindow: height < 700
    onModelInfoOpenChanged: if (modelInfoOpen) backend.prepareDownloadList(); else backend.setDownloadScope("video")
    readonly property bool manualEnvironment: s.offline.runtime_supported !== false && s.form.new_comfy && s.form.environment_method === "manual"
    readonly property bool usingRuntime: manualEnvironment && s.offline.runtime
    readonly property bool needsRuntime: s.page === "comfy" && manualEnvironment && !s.offline.runtime
    // An imported environment can take its models from packages or download them.
    readonly property bool offlineSelected: s.form.model_method === "manual" && !s.image_only
    readonly property bool needsPackages: s.page === "models" && offlineSelected && s.offline.models === 0 && s.form.model_dirs.length === 0
    readonly property int step: s.page === "comfy" ? 0 : s.page === "models" ? 1 : 2
    property string previousPage: ""
    property bool errorDetailsOpen: false
    property string previousError: ""
    // The interface text for a pair, the rule of web/i18n.js: English and Simplified Chinese are the text written here;
    // another language reads its file (the entry for both, then for the English, then the English itself). {name}
    // placeholders are filled from values. A binding through t() follows the language and its file, not every state change.
    readonly property string uiLanguage: s.ui_language || (s.zh ? "zh-Hans" : "en")
    readonly property var catalog: backend.catalog
    function fill(text, values) {
        return values ? String(text).replace(/\{(\w+)\}/g, (whole, name) => Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : whole) : text
    }
    // A button's name quoted in a sentence ("Connect again", “重新连接”, 「重新連線」, «Подключить снова», „Erneut verbinden“)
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
        return String(text ?? "").replace(/"([^"\n]{1,32})"|“([^“”\n]{1,32})”|「([^「」\n]{1,32})」|『([^『』\n]{1,32})』|«([^«»\n]{1,32})»|„([^„“”\n]{1,32})“/g,
            function (whole, a, b, c, d, e, f) {
                const name = a ?? b ?? c ?? d ?? e ?? f
                return whole.slice(0, whole.length - name.length - 1) + hold(name) + whole.slice(-1)
            })
    }
    // Russian and Ukrainian: a one- or two-letter preposition, conjunction or negation stays on the line of the word after
    // it (the page's SHORT_WORDS in web/i18n.js). Done where the text is shown; the language files keep plain spaces.
    readonly property var shortWords: ({
        ru: ["в", "во", "к", "ко", "с", "со", "о", "об", "от", "до", "по", "за", "на", "из", "у", "и", "а", "но", "да", "не", "ни"],
        uk: ["в", "у", "з", "із", "зі", "о", "до", "на", "по", "за", "від", "і", "й", "а", "та", "чи", "не", "ні"]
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
    function releaseSummary(value) { return value && value.release_notes ? value.release_notes[s.notes_zh ? "zh" : "en"].summary : "" }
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
        return head && line.indexOf(head) === 0 && line.length > head.length ? line.slice(head.length).replace(/^\s*[·:：]\s*/, "") : line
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
            return t("Downloading the prompt model · {done} / {total}", "正在下载提示词模型 · {done} / {total}", {done: gb(m.install.done), total: total}) + (more ? " · " + more : "")
        }
        if (m.checking) return t("Checking the prompt model…", "正在检查提示词模型…")
        if (m.failure) return m.failure
        if (m.install.state === "cancelled") return t("Prompt model download paused · {done} / {total}", "提示词模型下载已暂停 · {done} / {total}", {done: done, total: total})
        return t("You can also download the prompt model ({size}) to refine prompts before generating.", "可以再下载提示词模型（{size}），生成前会自动完善提示词。",
                 {size: sizeAndTime(m.total_bytes).replace(" · ", t(", ", "，"))})
    }
    function bytes(n) {
        // macOS counts in decimal units like Finder: 1.26 TB, 64.4 GB.
        if (s.decimal_sizes) {
            var units = [[1e12, " TB", 2], [1e9, " GB", 2], [1e6, " MB", 1]]
            for (var i = 0; i < units.length; i++)
                if (n >= units[i][0]) return parseFloat((n/units[i][0]).toFixed(units[i][2])) + units[i][1]
            return Math.round(n/1e3) + " KB"
        }
        return n >= 1073741824 ? (n/1073741824).toFixed(1)+" GiB" : (n/1048576).toFixed(1)+" MiB"
    }
    readonly property var disk: s.disk || null
    readonly property var diskChoices: disk ? disk.others : []
    readonly property var bestDisk: diskChoices.filter(function(d) { return d.enough })[0] || null
    property bool diskDialogOpen: false
    function diskLine() {
        var d = disk
        if (!d) return ""
        var named = {name: d.name, free: d.free, need: d.need}
        if (d.problem === "fat32") return t("\"{name}\" can't store files over 4 GB. Choose another disk.", "“{name}” 不能存放 4 GB 以上的文件，请换一块硬盘。", named)
        if (d.problem === "exfat") return t("\"{name}\" can't hold FreeVideo. Choose another disk.", "“{name}” 不能安装 FreeVideo，请换一块硬盘。", named)
        if (d.problem === "disconnected") return t("\"{name}\" is not connected. Connect it to continue.", "“{name}”没有连接，请接上这块硬盘。", named)
        if (d.problem === "read-only") return t("\"{name}\" is read-only. Choose another disk.", "“{name}” 不能写入，请换一块硬盘。", named)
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
    readonly property bool notAFault: s.failure.kind === "setup-busy" || s.failure.kind === "update-busy" || s.failure.kind === "busy"
    // A stopped installation is no fault either, but it keeps "Export report" and its button resumes.
    readonly property bool setupStopped: s.failure.kind === "setup-stopped" || s.failure.kind === "setup-stopped-session"
    // No NVIDIA card, or one below the supported generation: a report cannot change it, so no "Report a problem" (the
    // export stays). Driver problems keep it.
    readonly property bool unsupportedGpu: s.failure.kind === "gpu-vendor" || s.failure.kind === "gpu-architecture"
    readonly property bool diskFailure: !!disk && (s.failure.kind || "").indexOf("disk") === 0
    readonly property bool updateOffered: s.update.engine || (!!s.update.candidate && ["available", "downloading", "ready", "error", "cancelled"].indexOf(s.update.status) >= 0)
    // An engine update needs no download; offer it as the way to launch.
    // A card whose way out is the user's own step (open a newer launcher, move a file) marks itself manual:
    // retrying first cannot help, so it is not the primary action.
    readonly property bool manualFailure: !!s.retry_kind && s.failure.manual === true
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
    readonly property bool upgradeShown: !upgrade.dismissed && ["available", "low-disk", "downloading", "downloaded", "switching", "releasing", "releasable", "complete", "failed"].indexOf(upgrade.status) >= 0
    function upgradeHeadline() {
        var u = upgrade
        if (u.status === "available") return upgradeForFast ? t("The Fast level needs a different model", "极速档需要更换模型")
                                                            : t("A faster model is available for your GPU", "有适合这张显卡的更快模型")
        if (u.status === "low-disk") return upgradeForFast ? t("Not enough disk space to switch models", "磁盘空间不够，暂时无法更换模型")
                                                           : t("Not enough disk space for the faster model", "磁盘空间不够，暂时无法升级到更快的模型")
        if (u.status === "downloading") return upgradeForFast ? t("Downloading the new model", "正在下载新模型") : t("Downloading the faster model", "正在下载更快的模型")
        if (u.status === "downloaded" && u.waiting === "comfy") return t("Switching after FreeVideo is closed", "关闭 FreeVideo 后切换")
        // "After the current video" only while a video is running; otherwise the switch starts now, and the card says what
        // it says while switching.
        if (u.status === "downloaded" && u.video_running) return t("Switching after the current video", "当前视频完成后切换")
        if (u.status === "downloaded" || u.status === "switching") return upgradeForFast ? t("Switching models", "正在切换模型")
                                                                                         : t("Switching to the faster model", "正在切换到更快的模型")
        if (u.status === "releasing") return u.waiting ? t("Removing the old model after the current video", "当前视频完成后删除旧模型") : t("Removing the old model", "正在删除旧模型")
        if (u.status === "releasable") return u.in_use === "int8_convrot" ? t("The old model is still on disk", "旧模型仍占用磁盘空间")
                                                                           : t("Some model files are not in use", "有没在使用的模型文件")
        if (u.status === "complete" && u.in_use) return u.in_use === "int8_convrot" ? t("The old model was removed", "旧模型已删除")
                                                                             : t("Unused model files were removed", "没在使用的模型文件已删除")
        if (u.status === "complete") return upgradeForFast ? t("Switched to the new model", "已换用新模型") : t("Upgraded to the faster model", "已升级到更快的模型")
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
        if (code === "disk") return t("There is not enough free disk space for the model files. Free some space first.", "磁盘可用空间不足，放不下模型文件。请先腾出空间。")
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
                + t("With the model that supports Fast, you can use the Fast level; on this GPU, the other levels are about 5% slower. It downloads about {size}",
                    "换用支持极速档的模型后，就可以使用极速档；在这张显卡上，其他档位约慢 5%。需要下载约 {size}", {size: bytes(u.download_bytes)})
                + (lora ? t("; the old model stays so your LoRAs keep working, and no space is freed.", "；为了继续使用已有的 LoRA，旧模型会保留，空间不会释放。")
                        : t(", then removes the old model to free about {size}.", "，完成后删除旧模型，释放约 {size}。", {size: bytes(u.release_bytes)}))
                + t(" You can keep generating while it downloads.", "下载期间可以继续生成。")
        if (u.status === "available")
            return (u.resized ? t("Download size updated. ", "下载量已更新。") : "")
                + t("The faster model is {speed} and closer to the original quality. It downloads {size}", "更快的模型{speed}，画质也更接近原版。需要下载约 {size}",
                    {speed: speed, size: bytes(u.download_bytes)})
                + (lora ? t("; the old model stays so your LoRAs keep working, and no space is freed.", "；为了继续使用已有的 LoRA，旧模型会保留，空间不会释放。")
                        : t(", then removes the old model and frees about {size}.", "，完成后删除旧模型，释放约 {size}。", {size: bytes(u.release_bytes)}))
                + t(" You can keep generating while it downloads.", "下载期间可以继续生成。")
        if (u.status === "low-disk")
            return t("It needs about {required} free; {free} is free. Clean the download cache in Settings → Storage or free some space, then reopen FreeVideo.",
                     "需要约 {required} 可用空间，当前仅剩 {free}。可在“设置 → 存储”中清理下载缓存，或释放空间后重新打开 FreeVideo。",
                     {required: bytes(u.required_bytes), free: bytes(u.free_bytes)})
        if (u.status === "downloading")
            return u.progress && u.progress.unit === "bytes" && u.progress.total ? t("{done} / {total} · you can keep generating", "{done} / {total} · 可以继续生成", {done: bytes(u.progress.done), total: bytes(u.progress.total)})
                                                                                   : t("Checking the download…", "正在检查下载内容…")
        if (u.status === "downloaded" && u.waiting === "comfy")
            return t("FreeVideo was not started by the launcher, so it cannot be restarted automatically. Once it is closed, the switch starts; until then the current model keeps working.",
                     "FreeVideo 不是由启动器启动的，无法自动重启。关闭后会自动开始切换，在此之前当前模型照常可用。")
        if (u.status === "downloaded" || u.status === "switching")
            return t("Generation pauses for about 2 minutes during the switch; settings and videos are kept.", "切换期间暂停生成约 2 分钟，设置和视频会保留。")
        if (u.status === "releasable" && u.in_use === "int8_convrot")
            return upgradeForFast ? t("FreeVideo now uses the new model. Removing the old model frees about {size}; only its own files are removed.",
                                      "FreeVideo 已在使用新模型。删除旧模型可释放约 {size}，只删除旧模型自己的文件。", {size: bytes(u.release_bytes)})
                                  : t("FreeVideo now uses the faster model. Removing the old model frees about {size}; only its own files are removed.",
                                      "FreeVideo 已在使用更快的模型。删除旧模型可释放约 {size}，只删除旧模型自己的文件。", {size: bytes(u.release_bytes)})
        if (u.status === "releasable")
            return t("Removing unused model files frees about {size}; the model in use is not touched.", "删除未使用的模型文件可释放约 {size}，正在使用的模型不受影响。",
                     {size: bytes(u.release_bytes)})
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
                   : u.step === "switch" && !u.kept ? t("The previous model's files are all kept. Choose \"Retry\" on the setup page to restore it.", "原来的模型文件均已保留，可在安装页点“重试”恢复。")
                   : t("Your previous model is unchanged and still works. Select \"Try again\", or report a problem.", "原来的模型没有变化，可以继续使用。可以点“重试”，或提交问题。"))
        return ""
    }
    function updateHeadline() {
        var phase = s.update.phase
        if (phase === "downloading") return t("Downloading update {percent}", "正在下载更新 {percent}", {percent: percent(s.update.progress)})
        if (phase === "waiting") return t("Updating after the current video finishes", "当前视频生成完成后自动更新")
        if (phase === "restarting") return t("Restarting FreeVideo…", "正在重启 FreeVideo…")
        if (phase === "engine") return t("Updating…", "正在更新…")
        if (phase === "checking") return t("Checking for updates…", "正在检查更新…")
        if (s.update.status === "error") return t("Update incomplete", "更新未完成")
        if (s.update.candidate) return t("FreeVideo {version} is available", "FreeVideo {version} 可以更新", {version: releaseVersion(s.update.candidate)})
        return t("New engine {version} is ready", "新版引擎 {version} 已就绪", {version: releaseVersion(currentRelease)})
    }
    function updateExplanation() {
        var phase = s.update.phase
        if (phase === "downloading") return t("FreeVideo restarts when the download finishes. Models and settings are kept.", "下载完成后自动重启，模型和设置都会保留。")
        if (phase === "waiting") return t("Running videos are not interrupted. FreeVideo restarts on its own afterwards.", "不会中断正在生成的视频，完成后自动重启更新。")
        if (phase === "restarting" || phase === "engine") return t("FreeVideo restarts once; open pages refresh automatically.", "FreeVideo 会重启一次，已打开的页面会自动刷新。")
        if (phase === "checking") return ""
        if (s.update.status === "error" && s.update.error) return s.update.error
        if (s.update.candidate && s.update.manual) return t("Current version {version}. Download it and replace this version; models and settings are kept.",
            "当前版本 {version}。下载新版后替换当前版本，模型和设置会保留。", {version: releaseVersion(currentRelease)})
        if (s.update.candidate) return t("Current version {version}. Updating keeps your models and settings and takes about a minute.",
            "当前版本 {version}。更新会保留模型和设置，约需 1 分钟。", {version: releaseVersion(currentRelease)})
        return t("Installed engine {version}. Updating takes about a minute and keeps your models and settings.", "已安装引擎 {version}。更新约需 1 分钟，模型和设置都会保留。",
                 {version: engineVersion})
    }
    // A narrow window may wrap the waiting sentence; "自动继续" is not split in the middle.
    function keepTogether(text) { return String(text).replace("自动继续", "自\u2060动\u2060继\u2060续") }
    function primaryText() {
        if (s.retry_kind) return retryText()
        if (s.offline.status === "review") return t("Confirm & continue", "确认并继续")
        if (needsRuntime) return t("Choose environment package", "选择运行环境包")
        if (s.page === "comfy") return t("Continue", "继续")
        if (needsPackages) return t("Choose offline packages", "选择离线包")
        if (s.page === "models") return usingRuntime && !offlineSelected ? t("Download models & continue", "下载模型并继续") : t("Check & continue", "检查并继续")
        if (updateFirst) return t("Update & launch", "更新并启动")
        if (s.page === "launcher") return s.status === "open" ? t("Open FreeVideo", "打开 FreeVideo") : s.status === "restart-required" ? t("Connect again", "重新连接") : t("Launch FreeVideo", "启动 FreeVideo")
        return s.status === "review" ? t("Install & launch", "安装并启动") : s.status === "restart-required" ? t("Connect again", "重新连接") : t("Check & resume", "检查并继续")
    }
    function retryText() {
        if (s.retry_kind === "check") return t("Check again", "重新检查")
        // The stop note names this button.
        if (s.retry_kind === "install" && setupStopped) return t("Check & resume", "检查并继续")
        // The failure text names the button that rechecks, so the button carries the same name.
        if (s.retry_kind === "launch" && s.failure.kind === "disk") return t("Check again", "重新检查")
        if (s.retry_kind === "launch" && s.failure.kind === "comfy-restart") return t("Connect again", "重新连接")
        if (s.retry_kind === "launch") return t("Retry launch", "重试启动")
        if (s.retry_kind === "prepare" && usingRuntime && !offlineSelected) return t("Retry download", "重试下载")
        if (s.retry_kind === "import" || s.retry_kind === "prepare") return t("Retry import", "重试导入")
        return t("Retry installation", "重试安装")
    }
    onSChanged: {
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
        if (s.error !== previousError) {
            errorDetailsOpen = false
            if (s.error) Qt.callLater(function() { scroll.contentItem.contentY = 0 })
        }
        previousError = s.error
    }
    // A new page settles in rather than snapping.
    ParallelAnimation {
        id: pageEnter
        NumberAnimation { target: page; property: "opacity"; from: 0; to: 1; duration: 220; easing.type: Easing.OutCubic }
        NumberAnimation { target: pageShift; property: "y"; from: 8; to: 0; duration: 260; easing.type: Easing.OutCubic }
    }
    function askStop() {
        var choice = backend.stopChoice()
        if (choice.kind === "idle") backend.action("stop-engine", false)
        else if (choice.kind) stopAsk = choice
    }
    function stopQuestion(ask) {
        if (!ask) return ""
        var values = {count: ask.count}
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
    function askClose() {
        var choice = backend.closeChoice()
        if (choice) { closePlace = backend.returnPlace(); closeChoice = choice }
        else backend.close()
    }
    // The tray's Exit: only a video being generated, or one that may be, still gets the choice, so it is never stopped unasked.
    function exitAfterQuestions() {
        var choice = backend.closeChoice()
        if (choice === "generating" || choice === "unknown") { closePlace = backend.returnPlace(); closeChoice = choice }
        else backend.close()
    }
    function askExit() {
        if (s.busy && !s.cleanup.busy) closePending = true
        else exitAfterQuestions()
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
        color: win.color
        Rectangle { width: 1; color: theme.border; anchors.right: parent.right; height: parent.height }
        ColumnLayout {
            anchors.fill: parent; anchors.margins: win.narrow ? 8 : 16; spacing: 4
            // The FreeVideo wordmark, as in the creative workspace header.
            Image {
                objectName: "brandWordmark"
                source: "../assets/wordmark.png"; fillMode: Image.PreserveAspectFit
                visible: !win.narrow
                Layout.preferredWidth: 150; Layout.preferredHeight: 25
                Layout.topMargin: 14; Layout.leftMargin: 6; Layout.bottomMargin: 31
                smooth: true; mipmap: true
                Accessible.role: Accessible.Graphic; Accessible.name: "FreeVideo"
            }
            FNav { objectName: "navLauncher"; glyph: "play"; text: t("Launch", "启动"); iconOnly: win.narrow; Layout.fillWidth: true; selected: s.page === "launcher"; enabled: s.selected && !s.busy; onClicked: backend.action("launcher", false) }
            FNav { objectName: "navSetup"; glyph: "download"; text: t("Installation", "安装"); iconOnly: win.narrow; Layout.fillWidth: true; selected: s.page !== "launcher"; enabled: s.can_manage && !s.portable; onClicked: backend.action("setup", false) }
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
                    FText { text: s.overall.label || t("Preparing…", "正在准备…"); font.pixelSize: theme.micro; color: theme.muted; Layout.fillWidth: true; maximumLineCount: 1; elide: Text.ElideRight }
                }
            }
            FNav { glyph: "terminal"; text: t("Terminal", "终端"); iconOnly: win.narrow; Layout.fillWidth: true; selected: terminalOpen; onClicked: terminalOpen = !terminalOpen }
            FNav { objectName: "settingsButton"; glyph: "settings"; text: t("Settings", "设置"); iconOnly: win.narrow; Layout.fillWidth: true; onClicked: settingsOpen = true }
            FButton {
                id: versionInfoButton; objectName: "versionInfoButton"
                visible: !win.narrow
                text: (separateVersions ? t("Launcher ", "启动器 ") : "") + releaseVersion(currentRelease)
                flat: true; font.pixelSize: 11; Layout.topMargin: 12
                Accessible.name: t("Version & release notes", "版本与更新说明")
                onClicked: releaseNotesOpen = true
                contentItem: ColumnLayout {
                    spacing: 2
                    Text { objectName: "launcherVersionLabel"; text: versionInfoButton.text; font: versionInfoButton.font
                           color: versionInfoButton.hovered ? theme.text : theme.muted; horizontalAlignment: Text.AlignLeft; Layout.fillWidth: true }
                    Text { objectName: "engineVersionLabel"; visible: separateVersions; text: t("Engine {version}", "引擎 {version}", {version: engineVersion})
                           font.family: backend.fontFamily; font.pixelSize: 10; color: theme.muted; horizontalAlignment: Text.AlignLeft; Layout.fillWidth: true }
                }
            }
        }
    }

    Rectangle {
        id: content
        anchors.left: sidebar.right; anchors.right: parent.right; anchors.top: parent.top; anchors.bottom: terminalPanel.top
        color: theme.canvas
        Item {
            id: header; height: shortWindow ? 52 : 64; anchors.top: parent.top; width: parent.width
            // The setup guide sits over the centre of the page column; on a
            // narrow window it gives way to the controls on the right.
            Row {
                id: steps
                objectName: "setupSteps"
                visible: s.page !== "launcher"
                spacing: win.narrow ? 4 : win.compact ? 8 : 12
                anchors.verticalCenter: parent.verticalCenter
                x: win.narrow ? 12 : Math.max(20, Math.min((parent.width - width) / 2, headerTools.x - width - 16))
                Repeater {
                    model: [t("Runtime", "环境"), t("Models", "模型"), t("Install", "安装")]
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
                    visible: s.status === "open"; anchors.verticalCenter: parent.verticalCenter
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
            anchors.top: header.bottom; anchors.bottom: footer.top; width: parent.width
            clip: true; contentWidth: availableWidth
            ColumnLayout {
                id: page
                width: Math.min(scroll.availableWidth - (win.narrow ? 24 : win.compact ? 36 : 64), 820)
                x: (scroll.availableWidth-width)/2
                spacing: shortWindow ? 14 : 20
                transform: Translate { id: pageShift }
                Item { height: shortWindow ? 0 : 16 }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 8; Layout.bottomMargin: shortWindow ? 0 : 10
                    FText { objectName: "pageHeading"; horizontalAlignment: Text.AlignHCenter; text: s.page === "launcher" ? t("Your workspace", "工作空间") : s.page === "comfy" ? t("Set up FreeVideo", "安装 FreeVideo") : s.page === "models" ? t("Set up your models", "准备模型") : s.status === "review" ? t("Ready to install", "确认安装") : s.busy ? t("Setting things up", "正在准备 FreeVideo") : t("Continue your setup", "继续安装"); font.pixelSize: win.compact ? 26 : theme.hero; font.weight: Font.DemiBold; font.letterSpacing: -0.6; Layout.fillWidth: true }
                    FText { objectName: "actionNotice"; visible: !!s.action_notice; text: s.action_notice || ""; color: theme.muted; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter }
                    RowLayout {
                        objectName: "mainPageAddress"; visible: s.action_notice_key === "update_page_failed" && !!(s.update && s.update.release_page); Layout.fillWidth: true; spacing: 8
                        FText { text: (s.update && s.update.release_page) || ""; color: theme.text; elide: Text.ElideMiddle; Layout.fillWidth: true }
                        FButton { text: t("Copy address", "复制地址"); flat: true; implicitHeight: theme.heightSm; onClicked: backend.copy(s.update.release_page) }
                    }
                }

                FText { objectName: "operationBusyReason"; visible: !s.can_manage && !s.action_notice; text: s.busy_reason; color: theme.muted; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter }

                Rectangle {
                    id: failureCard
                    objectName: "failureCard"; visible: !!s.error; Layout.fillWidth: true
                    implicitHeight: failureBody.implicitHeight + 36; radius: theme.radiusMd
                    // A stopped installation is no error: the neutral card, not the red one.
                    color: setupStopped ? theme.surface : theme.dangerSubtle; border.color: setupStopped ? theme.border : theme.dangerLine
                    // A new problem settles in above the page, like other state cards.
                    transform: Translate { id: failureShift }
                    onVisibleChanged: if (visible) failureIn.restart()
                    ParallelAnimation {
                        id: failureIn
                        NumberAnimation { target: failureCard; property: "opacity"; from: 0; to: 1; duration: 220; easing.type: Easing.OutCubic }
                        NumberAnimation { target: failureShift; property: "y"; from: -6; to: 0; duration: 300; easing.type: Easing.OutCubic }
                    }
                    ColumnLayout {
                        id: failureBody; x: 18; y: 18; width: parent.width - 36; spacing: 10
                        FText { objectName: "failureTitle"; text: holdNames(s.failure.title) || t("Couldn’t complete this step", "暂时未能完成"); color: setupStopped ? theme.text : theme.danger; font.weight: Font.DemiBold; Layout.fillWidth: true }
                        // One paragraph per line, 8 px apart, so what happened, what to do and what it costs read apart.
                        ColumnLayout {
                            objectName: "failureParagraphs"; visible: !!(s.failure.detail || s.failure.action); Layout.fillWidth: true; spacing: 8
                            Repeater {
                                model: String(s.failure.detail || s.failure.action || "").split("\n").filter(line => line.trim().length > 0)
                                FText { text: holdNames(modelData); color: theme.text; Layout.fillWidth: true }
                            }
                        }
                        FText { visible: !!s.failure.note; text: holdNames(s.failure.note); color: theme.muted; Layout.fillWidth: true }
                        // What each download source returned: one short line per source.
                        FText { objectName: "failureSources"; visible: !!s.failure.sources; text: sourceLines(s.failure.sources); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        TextEdit {
                            objectName: "failurePath"; visible: !!s.failure.path; text: s.failure.path || ""; font.family: backend.fontFamily
                            readOnly: true; selectByMouse: true; wrapMode: Text.WrapAnywhere; textFormat: TextEdit.PlainText
                            color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                            selectionColor: theme.accentDim; selectedTextColor: theme.text
                        }
                        // Repair sets up again from the launcher's own engine, so it brings the update along.
                        FText { objectName: "repairUpdatesEngine"; visible: !!s.update.with_repair; Layout.fillWidth: true; color: theme.text
                                text: t("Repair also updates the engine to {version}.", "修复时会一并更新到新版引擎 {version}。", {version: releaseVersion(currentRelease)}) }
                        // The bundled Git did not start: the offline packages install without Git (README, Windows). Its own line under
                        // the advice, above the buttons.
                        FButton { objectName: "offlinePackagesLink"; visible: s.failure.kind === "bundled-git-start" && !!s.offline.runtime_supported; link: true; flat: true; flushLeft: true; Layout.maximumWidth: parent.width
                                  text: t("Or use the offline packages, no Git needed ↗", "也可以改用离线安装包，不需要 Git ↗"); onClicked: backend.link("https://github.com/FlashML-org/FreeVideo" + (win.uiLanguage.indexOf("zh") === 0 ? "/blob/main/README.zh-CN.md" : "") + "#windows") }
                        Flow {
                            // No row (and no space for one) when the card has no button to show.
                            objectName: "failureActions"; visible: !notAFault && !crowdedFolderNoButtons; Layout.fillWidth: true; spacing: 8
                            // Actions that resolve the problem first, then the report buttons.
                            FButton { objectName: "moveToDisk"; visible: diskFailure && s.form.new_comfy && !!bestDisk; enabled: !s.busy; primary: true
                                      text: bestDisk ? t("Install on \"{name}\"", "改装到“{name}”", {name: bestDisk.name}) : ""
                                      onClicked: backend.useDisk(bestDisk.path) }
                            FButton { objectName: "chooseDisk"; visible: diskFailure && s.form.new_comfy && diskChoices.length > (bestDisk ? 1 : 0); enabled: !s.busy
                                      text: t("Other disks…", "其他硬盘…"); onClicked: diskDialogOpen = true }
                            FButton { objectName: "diskCleanupButton"; visible: s.failure.kind === "disk"; enabled: s.can_cleanup; text: t("Clean download cache", "清理缓存"); onClicked: { settingsTab = "general"; settingsOpen = true; backend.cleanupDownloads(false) } }
                            FButton { objectName: "changeSource"; visible: s.failure.kind === "download" || s.failure.kind === "model-source"; text: t("Change source", "切换下载源"); onClicked: { settingsTab = "downloads"; settingsOpen = true } }
                            FButton { objectName: "changeAddress"; visible: s.failure.kind === "port-taken"; text: t("Change address", "更改地址"); onClicked: { settingsTab = "advanced"; settingsOpen = true } }
                            // A model folder that held too much to check: check again without it, or remove it under "Reuse models".
                            // Offline packages download nothing, so there the folder can only be removed (the main button).
                            FButton { objectName: "skipModelFolder"; visible: s.failure.kind === "model-folder-crowded" && !s.failure.offline; primary: true; enabled: !s.busy; width: Math.min(implicitWidth, parent.width)
                                      text: t("Skip this folder and download", "跳过此文件夹并下载"); onClicked: backend.skipModelFolder(s.failure.folder) }
                            FButton { objectName: "manageModelFolders"; visible: s.failure.kind === "model-folder-crowded" && !!s.failure.removable; primary: !!s.failure.offline; enabled: !s.busy; width: Math.min(implicitWidth, parent.width)
                                      text: t("Manage model folders", "管理模型文件夹"); onClicked: backend.manageModelFolder(s.failure.folder) }
                            FButton { objectName: "repairCardButton"; primary: true; visible: !!s.repair_offered; text: t("Repair", "修复"); onClicked: backend.action("repair", false) }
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
                            // A missing Visual C++ runtime: Microsoft's page, not the installer file itself; the person can fix it, so no report.
                            FButton { objectName: "vcRuntimeLink"; visible: s.failure.kind === "vc-runtime"
                                      text: t("Download runtime ↗", "下载运行库 ↗"); onClicked: backend.link("https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist") }
                            FButton { objectName: "exportError"; visible: !diskFailure && !notAFault && s.failure.kind !== "model-folder-crowded"; text: t("Export report", "导出报告"); enabled: s.report.status !== "running"; onClicked: startReportExport() }
                            FButton { objectName: "reportProblem"; visible: s.failure.kind !== "model-folder-crowded" && !diskFailure && !notAFault && !setupStopped && !unsupportedGpu && s.failure.kind !== "port-taken" && s.failure.kind !== "comfy-restart" && s.failure.kind !== "comfy-folder" && s.failure.kind !== "engine-folder-denied" && s.failure.kind !== "folder-name-invalid" && s.failure.kind !== "vc-runtime" && s.failure.kind !== "python-file-blocked"; text: reportOpened(s.error, s.failure.title || "") ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.error, s.failure.title || ""); onClicked: backend.reportProblem(plainText(s.error), plainText(s.failure.title || "")) }
                        }
                        FButton {
                            objectName: "showError"; visible: !notAFault; text: t("Technical details", "技术详情"); flat: true
                            leftPadding: 30; Layout.leftMargin: -8; onClicked: errorDetailsOpen = !errorDetailsOpen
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
                        FButton { objectName: "copyError"; visible: errorDetailsOpen && !diskFailure && !notAFault; text: t("Copy details", "复制详情"); onClicked: backend.copy(s.error) }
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
                    objectName: "comfyPage"
                    visible: s.page === "comfy"; Layout.fillWidth: true; spacing: shortWindow ? 14 : 20
                    FChoiceRow {
                        objectName: "comfyMethodChoice"; Layout.fillWidth: true
                        FChoice {
                            objectName: "newComfyMethod"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                            text: t("New installation", "全新安装")
                            detail: t("Prepare the runtime environment.", "准备运行环境。")
                            checked: s.form.new_comfy; enabled: !s.busy
                            onClicked: backend.edit("new_comfy", true)
                        }
                        FChoice {
                            objectName: "existingComfyMethod"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; Layout.fillHeight: true
                            text: t("Use existing ComfyUI", "使用已有 ComfyUI")
                            detail: t("Connect your existing installation.", "选择已有安装目录。")
                            checked: !s.form.new_comfy; enabled: !s.busy
                            onClicked: backend.edit("new_comfy", false)
                        }
                    }
                    FCard {
                        Layout.fillWidth: true; padding: shortWindow ? 16 : 22; spacing: 10
                        RowLayout {
                            objectName: "environmentMethods"; visible: s.form.new_comfy && s.offline.runtime_supported !== false; Layout.fillWidth: true; spacing: 12
                            FText { text: t("Install method", "安装方式"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                            FSegmented {
                                objectName: "environmentMethod"; Layout.preferredWidth: Math.min(340, parent.width * .72)
                                current: s.form.environment_method; enabled: !s.busy
                                options: [{value: "auto", label: t("Automatic", "自动安装")}, {value: "manual", label: t("Third-party download", "第三方下载")}]
                                onPicked: function(value) { backend.edit("environment_method", value) }
                                Accessible.name: t("Install method", "安装方式")
                            }
                        }
                        FDivider { visible: s.form.new_comfy && s.offline.runtime_supported !== false; Layout.fillWidth: true; Layout.topMargin: 4; Layout.bottomMargin: 4 }
                        FText { text: s.form.new_comfy ? t("Install location", "安装位置") : t("ComfyUI folder", "ComfyUI 目录"); font.weight: Font.DemiBold }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 8
                            FField { objectName: "installationPath"; Layout.fillWidth: true; value: s.form.new_comfy ? s.form.destination : s.form.comfy; placeholderText: t("Choose a folder", "选择文件夹"); enabled: s.can_manage; onEditingFinished: backend.edit(s.form.new_comfy ? "destination" : "comfy", text)
                                // Keep the recognizable end visible; hovering reveals the whole path.
                                hoverEnabled: true
                                FToolTip { objectName: "installationPathTooltip"; text: parent.text; delay: 500; visible: parent.hovered && parent.text.length > 0 && !win.dialogShown } }
                            FButton { objectName: "installationBrowse"; text: t("Browse…", "浏览…"); enabled: s.can_manage; implicitHeight: theme.height + 4; onClicked: backend.browse(s.form.new_comfy ? "destination" : "comfy") }
                        }
                        FText { objectName: "installationPathError"; visible: s.field_error.key === "destination"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                        FText { visible: !s.form.new_comfy; text: t("Uses your existing Python when available. A separate environment loads only FreeVideo.", "优先使用已有 Python；独立环境仅加载 FreeVideo。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        RowLayout {
                            objectName: "installDisk"; visible: !!disk; Layout.fillWidth: true; spacing: 8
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
                        objectName: "runtimeImportCard"; visible: manualEnvironment; Layout.fillWidth: true; padding: shortWindow ? 16 : 20; spacing: 10
                        RowLayout {
                            Layout.fillWidth: true
                            FText { text: t("Import environment package", "导入运行环境包"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                            FButton { objectName: "clearRuntime"; visible: usingRuntime; text: t("Use automatic download", "改用自动下载"); flat: true; enabled: !s.busy; onClicked: backend.clearRuntime() }
                        }
                        FText { objectName: "runtimeHelp"; Layout.fillWidth: true; color: theme.muted; font.pixelSize: theme.micro
                            text: usingRuntime ? t("Environment ready. Import the model packages in the next step.", "运行环境已就绪，下一步导入模型包。") : t("Download the Environment ZIP from ModelScope, then import it here. Model packages come next.", "从魔搭下载「运行环境」ZIP，在这里导入。模型包放在下一步。") }
                        Rectangle {
                            Layout.fillWidth: true; implicitHeight: runtimeContents.implicitHeight + 24; radius: theme.radiusSm
                            color: runtimeDrop.containsDrag ? theme.accentSubtle : theme.bg; border.color: runtimeDrop.containsDrag ? theme.accent : theme.sheen
                            DropArea { id: runtimeDrop; objectName: "runtimeDrop"; anchors.fill: parent; enabled: !s.busy
                                onDropped: function(drop) { if (drop.hasUrls) { backend.importPackages(drop.urls); drop.acceptProposedAction() } }
                            }
                            ColumnLayout {
                                id: runtimeContents; anchors.centerIn: parent; width: parent.width - 24; spacing: 8
                                FText { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; color: usingRuntime ? theme.success : theme.muted; font.pixelSize: theme.micro
                                    text: usingRuntime ? t("✓ Environment imported", "✓ 运行环境已导入") : t("Drop the Environment ZIP here — no extraction needed", "将「运行环境」ZIP 拖到这里，无需解压") }
                                Flow {
                                    Layout.alignment: Qt.AlignHCenter; Layout.maximumWidth: parent.width; spacing: 8
                                    FButton { objectName: "importRuntime"; text: usingRuntime ? t("Replace package…", "更换环境包…") : t("Choose environment ZIP…", "选择运行环境包…"); enabled: !s.busy; implicitHeight: theme.heightSm; onClicked: backend.browseRuntimePackage() }
                                    Repeater {
                                        model: runtimeLinks
                                        delegate: FButton { required property var modelData; required property int index; objectName: "runtimeShare-" + index; text: t("Download from ModelScope ↗", "从魔搭下载 ↗"); width: Math.min(implicitWidth, runtimeContents.width); flat: true; implicitHeight: theme.heightSm; onClicked: backend.link(modelData.url) }
                                    }
                                }
                            }
                        }
                        FMeter { visible: ["running", "preparing"].indexOf(s.offline.status) >= 0; Layout.fillWidth: true; fraction: win.fraction(s.offline); active: visible }
                        FText { visible: !!s.offline.detail; text: s.offline.detail + (number(s.offline.total) ? " · " + bytes(s.offline.done) + " / " + bytes(s.offline.total) : ""); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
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
                    FCard {
                        objectName: "modelLibraries"; visible: !s.image_only; Layout.fillWidth: true; padding: 20; spacing: 10
                        RowLayout {
                            Layout.fillWidth: true; spacing: 12
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 4
                                FText { text: t("Reuse models · optional", "复用已有模型（可选）"); font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText { text: t("Add folders to find matching models in their subfolders.", "添加总目录，自动匹配子文件夹中的模型。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            }
                            FButton { objectName: "addModelFolder"; text: t("Add folder", "添加目录"); enabled: s.can_manage; onClicked: backend.browse("model_dirs") }
                        }
                        Repeater {
                            model: s.form.model_dirs
                            delegate: Rectangle {
                                id: folderRow
                                required property string modelData; required property int index
                                // The folder a crowded-folder card sent the person to: in view, outlined, its Remove focused.
                                readonly property bool sentHere: modelData === s.focus_model_folder
                                objectName: "modelFolderRow-" + index
                                Layout.fillWidth: true; implicitHeight: 42; radius: theme.radiusSm; color: theme.bg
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
                                    FText { text: modelData; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1 }
                                    FButton { id: removeFolderButton; objectName: "removeModelFolder-" + index; text: t("Remove", "移除"); flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro; enabled: !s.busy; onClicked: backend.removeFolder(index) }
                                }
                            }
                        }
                    }
                    RowLayout {
                        visible: usingRuntime; Layout.fillWidth: true
                        FText { objectName: "runtimeReadyOnModels"; text: t("✓ Environment ready · now the models", "✓ 运行环境已就绪 · 接下来准备模型"); color: theme.success; Layout.fillWidth: true }
                        FButton { text: t("Change", "更改"); flat: true; enabled: !s.busy; onClicked: backend.action("back", false) }
                    }
                    FText { visible: !s.image_only; text: usingRuntime ? t("Where should the models come from?", "选择模型来源") : t("How would you like to get the rest?", "选择下载方式"); font.pixelSize: theme.strong; font.weight: Font.DemiBold; Layout.fillWidth: true; Layout.topMargin: 6 }
                    FChoiceRow {
                        // MiniMax H3 Image downloads by itself; the offline packages hold the video model.
                        objectName: "modelMethodChoice"; visible: !s.image_only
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
                        objectName: "offlineImportCard"; visible: offlineSelected; reveal: true; Layout.fillWidth: true; padding: 20; spacing: 14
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
                                FText { objectName: "offlinePackageGuide"; text: holdNames(s.offline.guide); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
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
                                        id: packageDrop; objectName: "packageDrop"; anchors.fill: parent; enabled: !s.busy
                                        onDropped: function(drop) { if (drop.hasUrls) { backend.importPackages(drop.urls); drop.acceptProposedAction() } }
                                    }
                                    ColumnLayout {
                                        id: dropContents; anchors.centerIn: parent; width: parent.width - 28; spacing: 10
                                        FIcon { kind: "download"; ink: packageDrop.containsDrag ? theme.accent : theme.muted; Layout.alignment: Qt.AlignHCenter; Layout.preferredWidth: 22; Layout.preferredHeight: 22 }
                                        FText { text: t("Drop model ZIPs here — no extraction needed", "将模型 ZIP 拖到这里，无需解压"); Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; font.pixelSize: theme.micro; color: theme.muted }
                                        FButton { objectName: "importPackages"; text: t("Choose model packages…", "选择模型包…"); enabled: !s.busy; Layout.alignment: Qt.AlignHCenter; Layout.maximumWidth: parent.width; implicitHeight: theme.height; onClicked: backend.browsePackages() }
                                    }
                                }
                            }
                        }
                        FMeter { visible: ["running", "preparing"].indexOf(s.offline.status) >= 0; Layout.fillWidth: true; fraction: win.fraction(s.offline); active: visible }
                        FText { visible: !!s.offline.detail; text: s.offline.detail + (number(s.offline.total) ? " · " + bytes(s.offline.done) + " / " + bytes(s.offline.total) : ""); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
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
                                text: t("Prompt model", "提示词模型")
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
                    FText { visible: s.offline.models > 0; text: "✓  " + t("Model packages: {count}", "已导入模型包：{count}", {count: s.offline.models}); color: theme.success; font.pixelSize: theme.micro; Layout.fillWidth: true }
                }

                FCard {
                    visible: s.page === "progress" && (s.busy || s.status === "review"); reveal: true
                    Layout.fillWidth: true; padding: 22; spacing: 14
                    RowLayout {
                        Layout.fillWidth: true; spacing: 16
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 4
                            FText { text: s.status === "review" ? t("Installation details", "安装内容") : s.overall.label || s.progress.label || t("Checking your installation", "正在检查安装"); font.pixelSize: theme.strong + 1; font.weight: Font.DemiBold; Layout.fillWidth: true }
                            // The plan's line (GPU, download, disk peak) belongs to the review; while installing,
                            // the step line already gives the download, so the card does not repeat it.
                            FText { objectName: "planSummary"; visible: !!s.summary && !s.busy; text: s.summary; color: theme.muted; font.pixelSize: theme.micro + 1; Layout.fillWidth: true }
                        }
                        FText { visible: s.busy; opacity: overallMeter.known ? 1 : 0; Behavior on opacity { NumberAnimation { duration: 200 } } text: Math.round(overallMeter.shown*100)+"%"; font.features: { "tnum": 1 }; font.pixelSize: 28; font.weight: Font.DemiBold; font.letterSpacing: -0.5; Layout.alignment: Qt.AlignTop }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 10; visible: s.busy
                        FMeter { id: overallMeter; objectName: "overallProgress"; Layout.fillWidth: true; fraction: win.fraction(s.overall); active: s.busy }
                        // One percentage on the card and no step counts. The time row holds at most two times:
                        // the elapsed time and, while something downloads, one estimate of what is left.
                        RowLayout {
                            Layout.alignment: Qt.AlignRight; spacing: 20; visible: !!s.elapsed
                            FText { objectName: "elapsedText"; text: t("Elapsed {time}", "已用时 {time}", {time: s.elapsed}); font.pixelSize: theme.micro; color: theme.muted }
                            FText { objectName: "remainingText"; visible: !!remainingText; text: remainingText; font.pixelSize: theme.micro; color: theme.muted }
                        }
                        Rectangle { visible: !!stepText; Layout.fillWidth: true; Layout.topMargin: 4; Layout.bottomMargin: 4; height: 1; color: theme.border }
                        // The step's numbers are in this one line; the bar under it shows the same progress without numbers.
                        FText { objectName: "stepText"; text: stepText; visible: !!stepText; Layout.fillWidth: true; font.pixelSize: theme.micro + 1 }
                        FMeter { objectName: "stepProgress"; visible: !!stepText && win.fraction(s.progress) >= 0; Layout.fillWidth: true; fraction: win.fraction(s.progress); active: s.busy; subdued: true }
                    }
                    ColumnLayout {
                        visible: s.status === "review"; Layout.fillWidth: true; spacing: 12
                        GridLayout {
                            Layout.fillWidth: true; columns: win.narrow ? 1 : 2; columnSpacing: 16; rowSpacing: win.narrow ? 2 : 8
                            FText { text: "ComfyUI"; color: theme.muted; font.pixelSize: theme.micro + 1 }
                            FText { text: s.review.comfy; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1; wrapMode: Text.NoWrap }
                            FText { text: "FreeVideo"; color: theme.muted; font.pixelSize: theme.micro + 1 }
                            FText { text: s.review.engine; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1; wrapMode: Text.NoWrap }
                        }
                        Rectangle { Layout.fillWidth: true; height: 1; color: theme.border }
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
                                        text: replacement.modelData.text.replace(/(\d) (GiB|MiB)/g, "$1\u00a0$2"); font.pixelSize: theme.micro + 1; Layout.fillWidth: true
                                    }
                                    FText {
                                        objectName: "replaceModelPath-" + replacement.index
                                        text: replacement.modelData.path; color: theme.muted; font.pixelSize: theme.micro
                                        wrapMode: Text.WrapAnywhere; Layout.fillWidth: true
                                    }
                                }
                            }
                        }
                        FCheck { objectName: "installConsent"; text: s.consent; checked: accepted; enabled: !s.setup_job_wait; onToggled: accepted = checked; Layout.fillWidth: true }
                        FButton { objectName: "planLicensesButton"; text: t("View licenses", "查看许可证"); flat: true; implicitHeight: theme.heightSm - 2; leftPadding: 32; font.pixelSize: theme.micro + 1; onClicked: licensesOpen = true }
                    }
                }

                FCard {
                    Layout.fillWidth: true; visible: s.page === "progress"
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
                                FText { objectName: "modelSize-" + modelData.id; visible: modelData.download > 0; text: bytes(modelData.download).replace(" ", "\u00a0"); font.pixelSize: theme.micro; color: theme.muted; font.features: { "tnum": 1 } }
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
                        reveal: true; Layout.fillWidth: true; padding: 18; spacing: 10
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
                        FButton { text: t("What's new", "更新内容"); flat: true; visible: !s.update.phase && !!availableRelease; implicitHeight: theme.heightSm; onClicked: releaseNotesOpen = true }
                        FButton { objectName: "updateBannerManualDownload"; text: t("Download from the release page ↗", "去发布页手动下载 ↗"); flat: true; visible: s.update.status === "error" && !!s.update.release_page; implicitHeight: theme.heightSm; onClicked: backend.link(s.update.release_page) }
                        FButton { objectName: "updateBannerReport"; text: reportOpened(s.update.error, t("Update", "更新")) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.update.error, t("Update", "更新")); flat: true; visible: s.update.status === "error" && !!s.update.error; implicitHeight: theme.heightSm; onClicked: backend.reportProblem(plainText(s.update.error), plainText(t("Update", "更新"))) }
                    }
                    FCard {
                        objectName: "modelUpgradeCard"
                        visible: upgradeShown
                        reveal: true; Layout.fillWidth: true; padding: 18; spacing: 10
                        color: upgrade.status === "failed" || upgrade.status === "low-disk" ? theme.surface : theme.accentSubtle
                        border.color: upgrade.status === "failed" || upgrade.status === "low-disk" ? theme.border : theme.accentDim
                        GridLayout {
                            // A narrow window puts the buttons under the words, so the words keep the card's width.
                            Layout.fillWidth: true; columnSpacing: 14; rowSpacing: 10; columns: win.narrow ? 2 : 3
                            FIcon { Layout.row: 0; Layout.column: 0; kind: upgrade.status === "releasable" ? "folder" : "download"; ink: upgrade.status === "failed" ? theme.muted : theme.accent; Layout.preferredWidth: 22; Layout.preferredHeight: 22 }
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
                            // Waiting for the user to close ComfyUI is not progress.
                            visible: ["downloading", "downloaded", "switching", "releasing"].indexOf(upgrade.status) >= 0 && upgrade.waiting !== "comfy"; Layout.fillWidth: true; active: visible
                            fraction: upgrade.status === "downloading" && upgrade.progress && upgrade.progress.fraction !== null && upgrade.progress.fraction !== undefined ? upgrade.progress.fraction : -1
                        }
                    }
                    FCard {
                        // A failed start is told once, by the problem card above; this card is for every other state.
                        objectName: "statusCard"; visible: !(s.status === "failed" && !!s.error); border.color: deviceCheck ? theme.warning : theme.border
                        Layout.fillWidth: true; padding: 26; spacing: 18
                        GridLayout {
                            id: statusHead
                            objectName: "statusHead"
                            // Every title in English and Chinese and as this language shows it, measured in the title's own font: when the longest one no longer fits
                            // beside the icon, the icon moves above it so the title keeps one line, whatever the state.
                            readonly property var titleTexts: ["FreeVideo is ready", "FreeVideo 已就绪", "Startup interrupted", "启动未完成", "Starting FreeVideo", "正在启动 FreeVideo", "FreeVideo stopped", "FreeVideo 已停止", "Restart FreeVideo", "请重启 FreeVideo", "Ready to launch", "准备就绪", "Stopping FreeVideo", "正在停止 FreeVideo"]
                            readonly property var shownTitles: [t("FreeVideo is ready", "FreeVideo 已就绪"), t("Startup interrupted", "启动未完成"), t("Starting FreeVideo", "正在启动 FreeVideo"),
                                t("FreeVideo stopped", "FreeVideo 已停止"), t("Restart FreeVideo", "请重启 FreeVideo"), t("Ready to launch", "准备就绪"), t("Stopping FreeVideo", "正在停止 FreeVideo")]
                            readonly property real titleNeed: { var f = statusTitle.font; return Math.max.apply(null, titleTexts.concat(shownTitles).concat([t("Check needed", "需要重新检查")]).map(function(x) { return Math.ceil(titleMetrics.advanceWidth(x)) })) }
                            readonly property bool stacked: titleNeed + 64 + columnSpacing > width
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
                                    scale: s.status === "open" ? 1 : 0; visible: scale > 0
                                    Behavior on scale { NumberAnimation { duration: 380; easing.type: Easing.OutBack } }
                                    FText { anchors.centerIn: parent; text: "✓"; color: theme.bg; font.pixelSize: 12; font.weight: Font.Bold }
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 6
                                // A failed start stays failed while another task (an import, a cleanup) runs: the controller's own tasks clear it first.
                                FText { id: statusTitle; objectName: "statusTitle"; readonly property int titleIndex: s.stopping ? 6 : s.status === "open" ? 0 : s.status === "failed" ? 1 : s.busy ? 2 : s.status === "restart-required" && s.engine_exit_text ? 3 : s.status === "restart-required" ? 4 : 5
                                    text: deviceCheck ? t("Check needed", "需要重新检查") : statusHead.shownTitles[titleIndex]; font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText { objectName: "statusDetail"; text: deviceCheck ? deviceChangeSentence() : s.status === "open" ? s.url : s.status === "restart-required" && s.engine_exit_text ? holdNames(s.engine_exit_text) : s.status === "restart-required" ? t("Restart FreeVideo after the update, then choose \"Connect again\".", "更新后需重启 FreeVideo，再点“重新连接”。") : s.status === "failed" ? t("FreeVideo did not start. See the message above.", "FreeVideo 未能启动，原因见上方。") : t("Your models and environment are connected.", "已连接模型与运行环境。"); color: theme.muted; Layout.fillWidth: true
                                    // On a narrow window the address stays one line; the middle gives way so the host and the language tail stay readable.
                                    wrapMode: win.narrow && s.status === "open" ? Text.NoWrap : Text.Wrap; elide: win.narrow && s.status === "open" ? Text.ElideMiddle : Text.ElideNone }
                                FText { objectName: "portMovedNote"; visible: s.status === "open" && s.port_from > 0; text: t("Port %1 is in use by another program, so FreeVideo now uses port %2 and will keep using this address.", "端口 %1 已被其他程序占用，FreeVideo 改用端口 %2，以后也使用这个地址。").arg(s.port_from).arg(s.port_to); font.pixelSize: 13; color: theme.muted; wrapMode: Text.WordWrap; Layout.fillWidth: true; Layout.topMargin: -2 }
                                FText { objectName: "pluginScopedNote"; visible: s.status === "open" && s.plugin_scoped; text: t("Some installed plugins are not compatible with FreeVideo, so only FreeVideo was loaded this time.", "部分已装的插件与 FreeVideo 不兼容，这次只载入了 FreeVideo。"); font.pixelSize: 13; color: theme.muted; wrapMode: Text.WordWrap; Layout.fillWidth: true; Layout.topMargin: -2 }
                            }
                        }
                        FButton { objectName: "deviceChangeCheck"; visible: deviceCheck; primary: true; Layout.leftMargin: statusHead.stacked ? 0 : 64 + statusHead.columnSpacing; text: t("Check again", "重新检查"); enabled: s.can_repair; onClicked: backend.action("repair", false) }
                        FMeter { objectName: "statusMeter"; visible: s.busy && s.status !== "failed"; Layout.fillWidth: true; fraction: win.fraction(s.overall); active: visible }
                        RowLayout {
                            visible: s.status === "open" || !!s.stopping; enabled: !s.stopping; Layout.fillWidth: true; spacing: 8
                            FButton { text: t("Copy address", "复制地址"); onClicked: backend.copy(s.url) }
                            FButton { text: t("Show terminal", "查看终端"); flat: true; onClicked: terminalOpen = true }
                            FButton { objectName: "stopEngine"; visible: !!s.can_stop_engine || !!s.stopping; text: t("Stop FreeVideo", "停止 FreeVideo"); flat: true; onClicked: askStop() }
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
                                    FButton { objectName: "copyLanAccessLink"; text: t("Copy link", "复制链接"); onClicked: backend.copy(modelData) }
                                }
                            }
                        }
                    }
                    FCard {
                        objectName: "installationCard"
                        Layout.fillWidth: true; padding: 22; spacing: 12
                        FText { text: t("Installation", "安装信息"); font.weight: Font.DemiBold }
                        GridLayout {
                            visible: !!s.form.comfy || !!s.form.engine
                            Layout.fillWidth: true; columns: 2; columnSpacing: 16; rowSpacing: 8
                            // A row appears only when it has a value.
                            FText { visible: !!s.form.comfy; text: "ComfyUI"; color: theme.muted; font.pixelSize: theme.micro + 1 }
                            FText { visible: !!s.form.comfy; text: s.form.comfy; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1 }
                            FText { visible: !!s.form.engine; text: "FreeVideo"; color: theme.muted; font.pixelSize: theme.micro + 1 }
                            FText { visible: !!s.form.engine; text: s.form.engine; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1 }
                        }
                        RowLayout {
                            spacing: 12; Layout.topMargin: 4
                            FButton { text: t("Create desktop shortcut", "创建桌面快捷方式"); implicitHeight: theme.height; font.pixelSize: theme.micro + 1; enabled: s.can_shortcut && !s.busy; onClicked: backend.action("shortcut", false) }
                            FText { text: ["created","present"].indexOf(s.shortcut.status) >= 0 ? "✓  " + t("Shortcut ready", "快捷方式已就绪") : ""; color: theme.success; font.pixelSize: theme.micro }
                        }
                        FText { objectName: "oldVersions"; visible: !!s.old_versions; text: "✓  " + s.old_versions; color: theme.success; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FText { objectName: "copiedModels"; visible: !!s.copied_models; text: s.copied_models || ""; color: theme.muted; font.pixelSize: theme.micro; wrapMode: Text.WordWrap; Layout.fillWidth: true }
                        FText { objectName: "archivesDone"; visible: !!s.archives_toast; text: s.archives_toast || ""; color: theme.success; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FCheck { visible: s.needs_consent; text: s.consent; checked: accepted; enabled: !s.setup_job_wait; onToggled: accepted = checked; Layout.fillWidth: true }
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
                            Layout.fillWidth: true; columnSpacing: 14; rowSpacing: 10; columns: width < 640 ? 1 : 2
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 4
                                FText { objectName: "imagePackTitle"; text: s.image_pack.title; font.weight: Font.DemiBold; Layout.fillWidth: true }
                                FText { objectName: "imagePackStatus"; visible: s.image_pack.install.state !== "failed"; text: s.image_pack.detail; color: theme.muted; Layout.fillWidth: true }
                            }
                            Flow {
                                id: imagePackActions
                                spacing: 14; Layout.fillWidth: parent.columns === 1; Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
                                // Wide: one row at its natural width. Narrow: the size takes the first line and the buttons start the next, aligned with it.
                                property real rowWidth: { var w = 0, n = 0; for (var i = 0; i < children.length; i++) if (children[i].visible) { w += children[i].implicitWidth; n++ } return w + Math.max(0, n - 1) * spacing }
                                Layout.minimumWidth: parent.columns === 1 ? 0 : rowWidth
                                Layout.preferredWidth: parent.columns === 1 ? -1 : rowWidth
                                FText { objectName: "imagePackSize"; width: imagePackActions.parent.columns === 1 ? imagePackActions.width : implicitWidth; text: gb(s.image_pack.total_bytes); color: theme.muted }
                                FButton { objectName: "imagePackInstall"; visible: !s.image_pack.ready && !(s.image_pack.repairable && s.image_pack.downloaded_bytes > 0) && !s.image_pack.busy; text: s.image_pack.downloaded_bytes > 0 ? t("Resume", "继续") : t("Download", "下载"); enabled: s.image_pack.can_act; onClicked: backend.imagePackAction("install") }
                                FButton { objectName: "imagePackCancel"; visible: s.image_pack.busy; text: t("Pause", "暂停"); flat: true; onClicked: backend.imagePackAction("cancel") }
                                FButton { objectName: "imagePackRepair"; visible: s.image_pack.repairable && s.image_pack.downloaded_bytes > 0 && !s.image_pack.busy; text: t("Repair", "修复"); enabled: s.image_pack.can_act; unavailable: s.image_pack.engine_state === "running"; onClicked: backend.imagePackAction("repair") }
                                FButton { objectName: "imagePackCheck"; visible: s.image_pack.ready && !s.image_pack.busy; text: t("Check files", "检查文件"); flat: true; enabled: s.image_pack.can_act; unavailable: s.image_pack.engine_state === "running"; onClicked: backend.imagePackAction("verify") }
                                FButton { objectName: "imagePackRemove"; visible: s.image_pack.removable_bytes > 0 && !s.image_pack.busy; text: t("Remove", "删除"); flat: true; enabled: s.image_pack.can_act; unavailable: s.image_pack.engine_state === "running"; onClicked: backend.imagePackAction("remove") }
                            }
                        }
                        FText { objectName: "imagePackEngineNote"; wrapMode: Text.WordWrap; visible: s.image_pack.engine_state === "running"; text: s.image_pack.engine_note; color: s.image_pack.engine_clicked ? theme.danger : theme.muted; Layout.fillWidth: true }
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
                        }
                    }
                    FCard {
                        objectName: "promptModelCard"
                        visible: !!s.prompt_model && !s.prompt_model.ready && (s.prompt_model.suggest || s.prompt_model.busy || s.prompt_model.checking
                                 || ["failed", "cancelled"].indexOf(s.prompt_model.install.state) >= 0)
                        Layout.fillWidth: true; padding: 22; spacing: 10
                        FText {
                            objectName: "promptModelText"; Layout.fillWidth: true; wrapMode: Text.WordWrap
                            text: holdNames(win.promptModelLine())
                        }
                        FMeter {
                            objectName: "promptModelProgress"; visible: s.prompt_model.busy; Layout.fillWidth: true; active: visible
                            fraction: s.prompt_model.install.total > 0 ? s.prompt_model.install.done / s.prompt_model.install.total : -1
                        }
                        Flow {
                            visible: !s.prompt_model.checking; Layout.fillWidth: true; spacing: 8
                            FButton { objectName: "promptModelDownload"; visible: !s.prompt_model.busy && !s.prompt_model.checking
                                // A download that stopped or failed carries on from where it was (the image pack row says it the same way); the
                                // sentence above names this key, so the two always agree.
                                text: s.prompt_model.install.state === "failed" || s.prompt_model.downloaded_bytes > 0 ? t("Resume", "继续") : t("Download", "下载")
                                enabled: !s.busy; onClicked: backend.promptModelAction("install") }
                            FButton { objectName: "promptModelPause"; visible: s.prompt_model.busy; text: t("Pause", "暂停"); onClicked: backend.promptModelAction("cancel") }
                            FButton { objectName: "promptModelDismiss"; visible: s.prompt_model.suggest; text: t("Don't ask again", "不再提示"); flat: true; onClicked: backend.dismissPromptHint() }
                            FButton { objectName: "promptModelReport"; visible: s.prompt_model.install.state === "failed"; text: reportOpened(win.promptModelLine(), t("Prompt model", "提示词模型")) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(win.promptModelLine(), t("Prompt model", "提示词模型")); flat: true; onClicked: backend.reportProblem(plainText(win.promptModelLine()), plainText(t("Prompt model", "提示词模型"))) }
                        }
                    }
                }

                Item { height: 18 }
            }
        }
        Rectangle {
            id: footer; objectName: "footer"
            height: win.narrow ? (narrowActions.twoRows ? 112 : s.setup_job_wait ? 84 : 64) : shortWindow ? 64 : 76
            anchors.bottom: parent.bottom; width: parent.width; color: theme.canvas
            Rectangle { height: 1; width: parent.width; color: theme.border }
            RowLayout {
                visible: !win.narrow
                anchors.fill: parent; anchors.leftMargin: 24; anchors.rightMargin: 24; spacing: 10
                FButton { objectName: win.narrow ? "" : "backButton"; text: t("Back", "上一步"); flat: true; visible: s.page === "models" || s.page === "progress"; enabled: !s.busy; onClicked: backend.action("back", false) }
                Item { Layout.fillWidth: true }
                FButton { visible: s.busy && !s.cleanup.busy && !s.stopping; text: t("Pause", "暂停"); onClicked: backend.action("stop", false) }
                FButton { objectName: win.narrow ? "" : "launchInstalledButton"; visible: updateFirst && s.retry_kind !== "launch"; flat: true; text: t("Launch current version", "启动当前版本"); onClicked: backend.action("primary", accepted) }
                FButton {
                    objectName: win.narrow ? "" : "primaryButton"; primary: !s.repair_offered && !(s.retry_kind === "launch" && engineUpdate.visible) && !manualFailure && !crowdedFolderCard && !deviceCheck; implicitWidth: Math.max(160, contentItem.implicitWidth+40); implicitHeight: theme.heightLg; waiting: !!s.setup_job_wait
                    text: s.setup_pending ? s.setup_wait_text : s.busy ? t("Working…", "正在处理…") : primaryText()
                    enabled: !s.busy && !s.setup_pending && !(s.page === "launcher" && s.needs_consent && !accepted)
                             && !(s.page === "progress" && s.status === "review" && !s.retry_kind && (!accepted || !!s.error))
                    onClicked: { if (s.retry_kind) { backend.action("retry", accepted); return } if (needsRuntime) { backend.browseRuntimePackage(); return } if (needsPackages) { backend.browsePackages(); return } if (updateFirst) { backend.update(""); return } backend.action(s.page === "launcher" && s.status === "open" ? "browser" : "primary", accepted) }
                }
            }
            Item {
                id: narrowActions
                visible: win.narrow
                anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12
                // Reserve another row only when the optional launch action needs it.
                readonly property bool twoRows: launchInstalled.visible &&
                    (backButton.visible ? backButton.width + 8 : 0) +
                    (pauseButton.visible ? pauseButton.width + 8 : 0) +
                    launchInstalled.width + 8 + primaryButton.implicitWidth > width
                FButton {
                    id: backButton; objectName: win.narrow ? "backButton" : ""
                    anchors.left: parent.left; y: narrowActions.twoRows ? 10 : (parent.height - height) / 2
                    text: t("Back", "上一步"); flat: true; visible: s.page === "models" || s.page === "progress"; enabled: !s.busy; onClicked: backend.action("back", false)
                }
                FButton {
                    id: pauseButton; anchors.left: backButton.visible ? backButton.right : parent.left; anchors.leftMargin: backButton.visible ? 8 : 0
                    y: (parent.height - height) / 2
                    visible: s.busy && !s.cleanup.busy && !s.stopping; text: t("Pause", "暂停"); onClicked: backend.action("stop", false)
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
                    id: primaryButton; objectName: win.narrow ? "primaryButton" : ""
                    anchors.right: parent.right; y: narrowActions.twoRows ? parent.height - height - 10 : (parent.height - height) / 2
                    primary: !s.repair_offered && !(s.retry_kind === "launch" && engineUpdate.visible) && !manualFailure && !crowdedFolderCard && !deviceCheck
                    leftPadding: 12; rightPadding: 12
                    singleLine: !s.setup_job_wait; waiting: !!s.setup_job_wait
                    implicitWidth: Math.max(120, contentItem.implicitWidth + leftPadding + rightPadding); implicitHeight: s.setup_job_wait ? Math.max(theme.heightLg, contentItem.implicitHeight + 18) : theme.heightLg
                    width: Math.min(implicitWidth, Math.max(0, narrowActions.width - (narrowActions.twoRows ? 0 :
                        (backButton.visible ? backButton.width + 8 : 0) + (pauseButton.visible ? pauseButton.width + 8 : 0) +
                        (launchInstalled.visible ? launchInstalled.width + 8 : 0))))
                    text: s.setup_pending ? keepTogether(s.setup_wait_text) : s.busy ? t("Working…", "正在处理…") : primaryText()
                    enabled: !s.busy && !s.setup_pending && !(s.page === "launcher" && s.needs_consent && !accepted)
                             && !(s.page === "progress" && s.status === "review" && !s.retry_kind && (!accepted || !!s.error))
                    onClicked: { if (s.retry_kind) { backend.action("retry", accepted); return } if (needsRuntime) { backend.browseRuntimePackage(); return } if (needsPackages) { backend.browsePackages(); return } if (updateFirst) { backend.update(""); return } backend.action(s.page === "launcher" && s.status === "open" ? "browser" : "primary", accepted) }
                }
            }
        }
    }

    Rectangle {
        id: terminalPanel; visible: height > 0; color: theme.bg; clip: true
        anchors.bottom: parent.bottom; anchors.left: sidebar.right; anchors.right: parent.right
        height: terminalOpen ? Math.min(300, win.height * 0.36) : 0
        Behavior on height { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
        Rectangle { height: 1; width: parent.width; color: theme.border }
        ColumnLayout {
            anchors.fill: parent; anchors.margins: 14; anchors.topMargin: 10; spacing: 8
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                FIcon { kind: "terminal"; ink: theme.muted; Layout.preferredWidth: 16; Layout.preferredHeight: 16 }
                FText { text: t("Terminal", "终端"); font.pixelSize: theme.micro; font.weight: Font.DemiBold; color: theme.muted; Layout.rightMargin: 8 }
                FComboBox {
                    visible: s.logs.length > 1; model: s.logs; textRole: "label"; Layout.fillWidth: true; Layout.maximumWidth: 260
                    onActivated: backend.terminal(s.logs[currentIndex].path)
                }
                Item { Layout.fillWidth: true }
                FButton { text: "×"; Accessible.name: t("Close terminal", "收起终端"); flat: true; implicitWidth: 30; implicitHeight: 28; leftPadding: 4; rightPadding: 4; onClicked: terminalOpen = false }
            }
            Flow {
                Layout.fillWidth: true; spacing: 6
                FButton { text: t("Copy log", "复制日志"); flat: true; implicitHeight: 28; leftPadding: 8; rightPadding: 8; font.pixelSize: theme.micro; onClicked: backend.copyLog() }
                FButton { text: t("Export report", "导出报告"); flat: true; implicitHeight: 28; leftPadding: 8; rightPadding: 8; font.pixelSize: theme.micro; enabled: s.report.status !== "running"; onClicked: startReportExport() }
                FButton { text: t("Clear", "清空"); flat: true; implicitHeight: 28; implicitWidth: 64; leftPadding: 8; rightPadding: 8; font.pixelSize: theme.micro; onClicked: backend.clearTerminal() }
            }
            FText { Layout.fillWidth: true; font.pixelSize: theme.micro; color: theme.muted; text: t("Copy or export the full log with private information hidden.", "可复制或导出完整日志，隐私信息已隐藏。") }
            ScrollView {
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar {}
                id: terminalScroll; Layout.fillWidth: true; Layout.fillHeight: true; clip: true
                TextArea {
                    id: terminalText; objectName: "terminalText"; text: s.log || t("Activity will appear here after startup.", "启动后将在这里显示运行记录。"); textFormat: TextEdit.PlainText
                    readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap; color: s.log ? theme.text : theme.disabled; font.family: theme.mono; font.pixelSize: 12; background: null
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

    FPopup {
        id: settings; objectName: "settingsDialog"
        visible: settingsOpen; onClosed: settingsOpen = false
        // Closing Settings leaves its sets of choices: a keyboard choice still waiting is picked first, as leaving with Tab.
        onAboutToHide: { proxyModeChoice.flush(); sourceChoiceGroup.flush() }
        width: Math.min(700, win.width-50); height: Math.min(700, win.height-50)
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        ColumnLayout {
            anchors.fill: parent; spacing: 18
            RowLayout { Layout.fillWidth: true; FText { text: t("Settings", "设置"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true } FButton { text: "×"; Accessible.name: t("Close settings", "关闭设置"); implicitWidth: 36; implicitHeight: theme.height; leftPadding: 4; rightPadding: 4; flat: true; onClicked: settingsOpen = false } }
            FSegmented {
                // Page tabs: two rows of equal tabs when their names do not fit on one.
                objectName: "settingsTabs"; wrap: "rows"
                Layout.fillWidth: true; current: settingsTab; onPicked: function(value) { settingsTab = value }
                options: [{value: "downloads", label: t("Downloads", "下载")}, {value: "general", label: t("Preferences", "偏好")}, {value: "advanced", label: t("Environment", "环境")}]
            }
            ScrollView {
                ScrollBar.vertical: FScrollBar {}
                ScrollBar.horizontal: FScrollBar { policy: ScrollBar.AlwaysOff }
                id: settingsScroll
                Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth; clip: true
                // The list never scrolls sideways; its hidden bar would take the clicks along the bottom edge.
                ColumnLayout {
                    width: settingsScroll.availableWidth - settingsScroll.ScrollBar.vertical.width; spacing: 18
                    FText { objectName: "settingsActionNotice"; visible: !!s.action_notice && s.action_notice !== s.busy_reason; text: s.action_notice || ""; color: theme.muted; Layout.fillWidth: true }
                    FText { objectName: "settingsBusyReason"; visible: (!s.can_manage || !s.can_cleanup) && (!s.action_notice || s.action_notice === s.busy_reason); text: s.busy_reason; color: theme.muted; Layout.fillWidth: true }
                    ColumnLayout {
                        Layout.fillWidth: true; visible: settingsTab === "downloads"; spacing: 20
                        FGroup {
                            Layout.fillWidth: true; title: t("Connection", "连接模式")
                            FSegmented {
                                // A keyboard choice is picked where the keys stop: each pick tests and switches the connection.
                                id: proxyModeChoice; objectName: "proxyMode"; settle: 500; Layout.fillWidth: true; current: s.proxy_mode
                                onPicked: function(value) { backend.selectProxyMode(value) }
                                options: [{value: "auto", label: t("Auto (recommended)", "自动（推荐）")}, {value: "proxy", label: t("Proxy only", "仅代理")}, {value: "direct", label: t("Direct only", "仅直连")}]
                            }
                            FText {
                                text: s.proxy_mode === "proxy" ? t("Use the current proxy. No direct fallback.", "沿用当前代理，不尝试直连。") : s.proxy_mode === "direct" ? t("Download directly, ignoring proxies.", "忽略代理，直接下载。") : t("Compare proxy and direct connections automatically.", "自动测速，择优使用代理或直连。")
                                color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                            }
                        }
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
                                columns: fitsBeside(width - speedTestButton.implicitWidth - columnSpacing, speedTitle.text, speedNote.text) ? 2 : 1
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { id: speedTitle; text: t("Connection speed", "连接速度"); Layout.fillWidth: true }
                                    FText { id: speedNote; text: s.probe.status === "running" ? t("Testing sources: {done}/{total}", "正在测速：{done}/{total}", {done: s.probe.progress?.done || 0, total: s.probe.progress?.total || "…"}) : t("Compare sources on this computer.", "比较本机下载源速度。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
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
                            Layout.fillWidth: true; title: t("Hugging Face token · optional", "Hugging Face 令牌 · 可选")
                            FField { Layout.fillWidth: true; echoMode: TextInput.Password; placeholderText: s.token_set ? t("Token set for this session", "本次已设置令牌") : "hf_…"; enabled: !s.busy; onEditingFinished: backend.edit("token", text) }
                            FText { objectName: "tokenError"; visible: s.field_error.key === "token"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            GridLayout {
                                Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 4
                                columns: fitsBeside(width - tokenLinkButton.implicitWidth - columnSpacing, "", tokenNote.text) ? 2 : 1
                                FText { id: tokenNote; text: t("Use your account's download quota. Kept for this session only.", "使用账号下载额度，仅本次打开有效。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                FButton { id: tokenLinkButton; objectName: "tokenLinkButton"; text: t("Get a token ↗", "获取令牌 ↗"); flat: true; implicitHeight: theme.heightSm - 2; font.pixelSize: theme.micro + 1; onClicked: backend.link("https://huggingface.co/settings/tokens") }
                            }
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; visible: settingsTab === "general"; spacing: 20
                        FGroup {
                            Layout.fillWidth: true; title: t("General", "通用")
                            RowLayout {
                                Layout.fillWidth: true; spacing: 12
                                FText { text: t("Interface language", "界面语言"); Layout.fillWidth: true }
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
                                // Beside the words while they keep a fair width; under them in a narrow window, so no word breaks.
                                objectName: "updatesRow"
                                Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                                columns: fitsBeside(width - checkUpdatesButton.implicitWidth - columnSpacing, updatesTitle.text, updatesNote.text) ? 2 : 1
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { id: updatesTitle; text: t("Updates", "更新"); Layout.fillWidth: true }
                                    FText { id: updatesNote; text: t("Settings are kept in Documents across updates.", "设置保存在文档目录中，更新后保留。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                }
                                FButton { id: checkUpdatesButton; objectName: "checkUpdatesButton"; text: s.update.check_requested ? s.update.check_text : t("Check for updates", "检查更新"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: { manualUpdate = true; backend.checkUpdates("") } }
                            }
                            FButton { text: t("Version & release notes", "版本与更新说明") + " · " + releaseVersion(currentRelease); flat: true; Layout.fillWidth: true; onClicked: releaseNotesOpen = true }
                        }
                        FGroup {
                            Layout.fillWidth: true; title: t("Local network", "局域网")
                            FSwitch { objectName: "lanAccessSwitch"; Layout.fillWidth: true; text: t("LAN access", "局域网访问"); checked: !!s.form.lan_access; enabled: !s.busy; onToggled: backend.edit("lan_access", checked) }
                            FText { objectName: "lanAccessMessage"; text: s.lan_message || ""; visible: !!text; color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FText { objectName: "lanAccessHint"; text: s.lan_password_set ? t("When on, other devices on the same network can open FreeVideo with the link below and enter the password the first time.", "开启后，同一网络中的其他设备可以用下面的链接打开 FreeVideo，第一次打开时要输入密码。") : t("When on, other devices on the same network can open FreeVideo with the link below. Anyone with the link can use it, so keep it private.", "开启后，同一网络中的其他设备可以用下面的链接打开 FreeVideo。拿到链接的人都能使用，请勿公开。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            // The Chinese line breaks after the comma, keeping the second half whole.
                            Flow {
                                objectName: "lanFirewallHint"
                                visible: Qt.platform.os === "windows" && !!s.form.lan_access && !(s.lan_qr && s.lan_qr.length > 0)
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
                                columns: width < 460 ? 1 : 2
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
                                    columns: width < 460 ? 1 : 2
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
                                    columns: width < 460 ? 1 : 2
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
                            Layout.fillWidth: true; title: t("Storage", "存储")
                            RowLayout {
                                Layout.fillWidth: true; spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { text: t("Download cache", "下载缓存"); Layout.fillWidth: true }
                                    FText {
                                        objectName: "cleanupStatus"; Layout.fillWidth: true; font.pixelSize: theme.micro
                                        color: s.cleanup.status === "error" ? theme.danger : theme.muted
                                        text: s.cleanup.status === "scanning" ? t("Checking…", "正在检查…") :
                                            s.cleanup.status === "cleaning" ? t("Cleaning…", "正在清理…") :
                                            s.cleanup.status === "ready" ? (s.cleanup.bytes > 0 ? t("About {size} can be freed. Models, environments and videos are kept.", "约 {size} 可清理，保留模型、运行环境和视频。", {size: bytes(s.cleanup.bytes)}) : t("Nothing to clean.", "暂无可清理的下载缓存。")) :
                                            s.cleanup.status === "complete" ? (s.cleanup.skipped ? t("Freed {size}. Some files changed; check again.", "已释放 {size}。部分文件已变化，请重新检查。", {size: bytes(s.cleanup.released_bytes || 0)})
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
                            FDivider { objectName: "archivesStorageDivider"; visible: !!s.archives }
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
                                visible: ["available", "low-disk", "downloading", "downloaded", "switching", "releasing", "releasable", "complete", "failed"].indexOf(upgrade.status) >= 0
                                Layout.fillWidth: true; spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { text: t("Video model", "视频模型"); Layout.fillWidth: true }
                                    FText {
                                        objectName: "modelStorageStatus"; Layout.fillWidth: true; font.pixelSize: theme.micro; color: theme.muted; wrapMode: Text.WordWrap
                                        text: upgrade.status === "available" && upgradeForFast
                                                    ? t("A model that supports the Fast level: about {size} to download; on this GPU, the other levels are about 5% slower with it.",
                                                        "支持极速档的模型：下载约 {size}；在这张显卡上，换用后其他档位约慢 5%。", {size: bytes(upgrade.download_bytes)})
                                            : upgrade.status === "available" ? (upgrade.release_bytes
                                                    ? t("A faster model is available: about {size} to download, about {freed} freed afterwards.", "有更快的模型：下载约 {size}，完成后删除旧模型，释放约 {freed}。",
                                                        {size: bytes(upgrade.download_bytes), freed: bytes(upgrade.release_bytes)})
                                                    : t("A faster model is available: about {size} to download.", "有更快的模型：下载约 {size}。", {size: bytes(upgrade.download_bytes)}))
                                            : upgrade.status === "releasable" ? (upgrade.in_use === "int8_convrot"
                                                    ? t("The old model is no longer used; about {size} can be freed.", "旧模型已不再使用，删除可释放约 {size}。", {size: bytes(upgrade.release_bytes)})
                                                    : t("Model files not in use; about {size} can be freed.", "有没在使用的模型文件，删除可释放约 {size}。", {size: bytes(upgrade.release_bytes)}))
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
                            Layout.fillWidth: true; title: t("Compatibility", "兼容性"); visible: Qt.platform.os !== "osx"
                            RowLayout {
                                Layout.fillWidth: true
                                FText { text: t("Level", "档位"); Layout.fillWidth: true }
                                // The level's name: the word before " · " in compatibility.LEVELS.
                                FText { objectName: "compatibilityLevel"; text: s.compatibility.available && s.compatibility.levels && s.compatibility.levels[s.compatibility.level || 0] ? t(s.compatibility.levels[s.compatibility.level || 0].en.split(" · ")[0], s.compatibility.levels[s.compatibility.level || 0].zh.split(" · ")[0]) : "—"; color: s.compatibility.available ? theme.accent : theme.disabled; font.weight: Font.DemiBold }
                            }
                            FSlider { objectName: "compatibilitySlider"; Layout.fillWidth: true; from: 0; to: 3; stepSize: 1; value: s.compatibility.level || 0; enabled: s.compatibility.available && !s.busy; snapMode: Slider.SnapAlways; onMoved: backend.compatibilityLevel(Math.round(value)) }
                            FText { objectName: "compatibilityNote"; text: s.compatibility.available ? t("Applies to the next generation; higher levels are slower and may slightly change the picture.", "从下次生成起生效，档位越高越慢，画面可能略有变化。") : t("Available after hardware setup.", "完成硬件检查后可调整。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FDivider {}
                            FSwitch { objectName: "compatibilityAutomatic"; Layout.fillWidth: true; text: t("Raise the level automatically after an unexpected interruption", "异常中断后自动提高兼容档位"); checked: !!s.compatibility.automatic; enabled: s.compatibility.available && !s.busy; onToggled: backend.compatibility(s.compatibility.level, checked) }
                        }
                        FButton { text: t("Qt notices & licenses ↗", "Qt 组件与许可证 ↗"); flat: true; implicitHeight: theme.heightSm; leftPadding: 4; font.pixelSize: theme.micro; onClicked: backend.link("https://doc.qt.io/qt-6/licenses-used-in-qt.html") }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; visible: settingsTab === "advanced"; spacing: 20; enabled: s.can_manage
                        FGroup {
                            Layout.fillWidth: true; title: t("Server address", "服务地址")
                            FField { objectName: "listenAddress"; Layout.fillWidth: true; value: s.form.url; enabled: !s.form.lan_access; onEditingFinished: backend.edit("url", text) }
                            FText { objectName: "addressError"; visible: s.field_error.key === "url"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FText { objectName: "listenAddressHint"; text: s.lan_password_set ? t("With 0.0.0.0 or this computer's LAN IP, devices on the same network can open FreeVideo without the password.", "填 0.0.0.0 或本机的局域网 IP 后，同一网络中的设备不用密码就能打开 FreeVideo。") : t("With 0.0.0.0 or this computer's LAN IP, devices on the same network can open FreeVideo without the access link.", "填 0.0.0.0 或本机的局域网 IP 后，同一网络中的设备不需要访问链接就能打开 FreeVideo。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FText { visible: Qt.platform.os === "windows"; text: t("Windows will ask for permission. Check \"Private networks\", then click \"Allow access\".", "Windows 会弹出确认框，请勾选“专用网络”，再点“允许访问”。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        }
                        FGroup {
                            Layout.fillWidth: true; title: t("Folders · optional", "目录 · 可选"); enabled: !s.portable
                            FText { text: t("Engine folder", "引擎目录"); font.pixelSize: theme.micro; color: theme.muted }
                            RowLayout { Layout.fillWidth: true; spacing: 8; FField { Layout.fillWidth: true; value: s.form.engine; placeholderText: t("Automatic", "自动选择"); onEditingFinished: backend.edit("engine", text) } FButton { objectName: "engineBrowse"; text: t("Browse…", "浏览…"); enabled: s.can_manage; implicitHeight: theme.height + 4; onClicked: backend.browse("engine") } }
                            FText { objectName: "engineError"; visible: s.field_error.key === "engine"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                            FText { text: t("Python environment", "Python 环境"); font.pixelSize: theme.micro; color: theme.muted; Layout.topMargin: 4 }
                            FField { Layout.fillWidth: true; value: s.form.python; placeholderText: Qt.platform.os === "windows" ? t("Path to python.exe", "python.exe 的路径") : t("Path to python", "python 的路径"); onEditingFinished: backend.edit("python", text) }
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
                        visible: !!s.error; Layout.fillWidth: true; implicitHeight: settingsError.implicitHeight + 28; radius: theme.radiusMd; color: theme.dangerSubtle; border.color: theme.dangerLine
                        ColumnLayout {
                            id: settingsError; x: 14; y: 14; width: parent.width - 28; spacing: 8
                            FText { text: holdNames(s.failure.title + "\n" + (s.failure.action || s.failure.detail)); color: theme.danger; font.pixelSize: theme.micro + 1; Layout.fillWidth: true }
                            FText { objectName: "settingsFailureSources"; visible: !!s.failure.sources; text: sourceLines(s.failure.sources); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            TextEdit {
                                objectName: "settingsFailurePath"; visible: !!s.failure.path; text: s.failure.path || ""; font.family: backend.fontFamily
                                readOnly: true; selectByMouse: true; wrapMode: Text.WrapAnywhere; textFormat: TextEdit.PlainText
                                color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                                selectionColor: theme.accentDim; selectedTextColor: theme.text
                            }
                            Flow {
                                Layout.fillWidth: true; spacing: 8
                                FButton { text: t("Copy details", "复制详情"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: backend.copy(s.error) }
                                FButton { text: t("Export report", "导出报告"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.report.status !== "running"; onClicked: startReportExport() }
                                FButton { objectName: "settingsReportProblem"; visible: !unsupportedGpu && s.failure.kind !== "comfy-folder" && s.failure.kind !== "engine-folder-denied" && s.failure.kind !== "folder-name-invalid" && s.failure.kind !== "vc-runtime" && s.failure.kind !== "python-file-blocked"; text: reportOpened(s.error, s.failure.title || "") ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.error, s.failure.title || ""); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: backend.reportProblem(plainText(s.error), plainText(s.failure.title || "")) }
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
                readonly property bool stacked: win.narrow || rowWidth > width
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
        id: updateDialog; visible: updateDialogWanted && !archivesDialog.visible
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
            FText { objectName: "updateActionNotice"; visible: !!s.action_notice; text: s.action_notice || ""; color: theme.muted; Layout.fillWidth: true }
            RowLayout {
                objectName: "updatePageAddress"; visible: s.action_notice_key === "update_page_failed" && !!(s.update && s.update.release_page); Layout.fillWidth: true; spacing: 8
                FText { text: (s.update && s.update.release_page) || ""; color: theme.text; elide: Text.ElideMiddle; Layout.fillWidth: true }
                FButton { text: t("Copy address", "复制地址"); flat: true; implicitHeight: theme.heightSm; onClicked: backend.copy(s.update.release_page) }
            }
            RowLayout {
                Layout.fillWidth: true
                // An update is named by its version in the notes below; the window has no title for it.
                FText { visible: !s.update.candidate; text: s.update.engine ? t("Engine update", "引擎更新") : t("Updates", "更新"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
                Item { visible: !!s.update.candidate; Layout.fillWidth: true }
                FButton { objectName: "updateCloseButton"; text: "×"; flat: true; Accessible.name: t("Close", "关闭"); onClicked: { manualUpdate = false; backend.dismissUpdate() } }
            }
            FText { objectName: "updateDialogText"; text: s.update.phase === "waiting" ? t("A video is still generating. FreeVideo restarts and updates as soon as it finishes.", "还有视频正在生成，完成后会自动重启并更新。") : s.update.status === "ready" && s.update.candidate ? t("Downloaded. Restart to finish; models and settings are kept.", "下载完成，重启可完成更新，模型和设置都会保留。") : s.update.candidate && s.update.manual ? t("FreeVideo ", "FreeVideo ") + releaseVersion(s.update.candidate) + t(" is available (current ", " 已发布（当前 ") + releaseVersion(currentRelease) + t("). Download it and replace this version; models and settings are kept.", "）。下载新版后替换当前版本，模型和设置会保留。") : s.update.candidate ? t("FreeVideo ", "FreeVideo ") + releaseVersion(s.update.candidate) + t(" is available (current ", " 已发布（当前 ") + releaseVersion(currentRelease) + t("). Updating keeps your models and settings. FreeVideo restarts after the download; running videos finish first.", "）。更新会保留模型和设置，下载完成后自动重启；正在生成的视频会先完成。") : s.update.engine ? t("This launcher already includes engine ", "启动器已带有新版引擎 ") + releaseVersion(currentRelease) + t(" (installed: ", "（已安装 ") + engineVersion + (s.status === "open" ? t("). Updating takes about a minute, restarts FreeVideo once and keeps your models and settings.", "）。更新约需 1 分钟，会重启一次 FreeVideo，模型和设置都会保留。") : t("). Updating takes about a minute, then FreeVideo starts; models and settings are kept.", "）。更新约需 1 分钟，完成后自动启动，模型和设置都会保留。")) : s.update.status === "current" ? t("You're up to date.", "已是最新版本。") : s.update.status === "development" ? t("Running from source. Update with Git.", "当前从源码运行，请通过 Git 更新。") : s.update.status === "error" ? t("Could not check for updates.", "暂时无法检查更新。") : t("Checking the latest release…", "正在检查最新版本…"); color: theme.muted; Layout.fillWidth: true }
            FText { objectName: "updateDialogError"; visible: !!s.update.error; text: s.update.error || ""; color: theme.danger; Layout.fillWidth: true; font.pixelSize: theme.micro }
            // Under the reason, one row from its left edge; the buttons wrap only when the window is too narrow.
            Flow {
                objectName: "updateFailureActions"; Layout.fillWidth: true; spacing: 8
                visible: s.update.status === "error" && (!!s.update.release_page || !!s.update.error)
                FButton { objectName: "updateManualDownloadButton"; text: t("Download from the release page ↗", "去发布页手动下载 ↗"); flat: true; visible: s.update.status === "error" && !!s.update.release_page; onClicked: backend.link(s.update.release_page) }
                FButton { objectName: "updateDialogReport"; text: reportOpened(s.update.error, t("Update", "更新")) ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.update.error, t("Update", "更新")); flat: true; visible: s.update.status === "error" && !!s.update.error; onClicked: backend.reportProblem(plainText(s.update.error), plainText(t("Update", "更新"))) }
            }
            FMeter { Layout.fillWidth: true; visible: s.update.status === "downloading"; active: true; fraction: s.update.progress && s.update.progress.total ? s.update.progress.done/s.update.progress.total : -1 }
            FReleaseNotes { t: win.t; objectName: "updateReleaseNotes"; visible: !!availableRelease; Layout.fillWidth: true; room: updateDialog.availableWidth; release: availableRelease; earlier: availableEarlier; zh: !!s.notes_zh; heading: releaseVersion(availableRelease) }
            FButton { text: t("Version & release notes", "版本与更新说明"); flat: true; Layout.maximumWidth: updateContents.width; onClicked: releaseNotesOpen = true }
            }
            }
            FScrollFade { objectName: "updateDialogFade"; view: updateScroll; barWidth: updateScroll.ScrollBar.vertical.width }
            RowLayout {
                id: updateActions; Layout.fillWidth: true
                FButton { objectName: "updateLaterButton"; text: s.update.candidate || s.update.engine ? t("Later", "稍后更新") : t("Close", "关闭"); flat: true; onClicked: { manualUpdate = false; backend.dismissUpdate() } }
                Item { Layout.fillWidth: true }
                FButton { objectName: "updateNowButton"; text: s.update.status === "error" ? t("Retry update", "重试更新") : s.update.status === "ready" && s.update.candidate ? t("Restart & update", "重启并更新") : s.update.manual && s.update.candidate ? t("Download ↗", "去下载 ↗") : s.update.candidate || s.update.engine ? t("Update now", "立即更新") : t("Check again", "重新检查"); primary: true; enabled: ["checking","downloading"].indexOf(s.update.status) < 0 && s.update.phase !== "waiting"; onClicked: { manualUpdate = (!!s.update.candidate || !s.update.engine) && !(s.update.manual && s.update.candidate); backend.update("") } }
            }
        }
    }

    // The licences a consent accepts, one row each, opened from "View licenses".
    FPopup {
        objectName: "licensesDialog"; visible: licensesOpen; onClosed: licensesOpen = false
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
                    FText { text: t("Licenses", "许可证"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true; Layout.bottomMargin: 4 }
                    Repeater {
                        // Indexed, so a status refresh with an equal list keeps the rows (and their hover).
                        model: (s.licenses || []).length
                        delegate: ColumnLayout {
                            required property int index
                            readonly property var row: s.licenses[index] || ({})
                            objectName: "license-" + (row.key || index)
                            Layout.fillWidth: true; spacing: 12
                            FDivider { visible: index > 0 }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { id: licenseName; text: row.name || ""; font.pixelSize: theme.body - 1; font.weight: Font.DemiBold; Layout.fillWidth: true }
                                    FText { text: row.license || ""; color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                    FText { objectName: "licenseTerms"; visible: !!row.terms; text: row.terms || ""; color: theme.muted; font.pixelSize: theme.micro - 1; Layout.fillWidth: true; Layout.topMargin: 2 }
                                }
                                FButton {
                                    objectName: "licenseLink"; link: true; flat: true
                                    text: t("View ↗", "查看 ↗")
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
                    FText { text: t("Version & release notes", "版本与更新说明"); font.pixelSize: theme.section + 2; font.weight: Font.DemiBold; Layout.fillWidth: true }
                    FReleaseNotes { t: win.t; visible: !!s.update.candidate; Layout.fillWidth: true; room: releaseNotesPopup.availableWidth; release: s.update.candidate; earlier: s.update.candidate_earlier || []; zh: !!s.notes_zh; heading: releaseVersion(s.update.candidate) }
                    FDivider { visible: !!s.update.candidate }
                    FReleaseNotes { t: win.t; objectName: "currentReleaseNotes"; Layout.fillWidth: true; room: releaseNotesPopup.availableWidth; release: currentRelease; zh: !!s.notes_zh; heading: (separateVersions ? t("Launcher", "启动器") : t("Current version", "当前版本")) + " · " + releaseVersion(currentRelease) }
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
        title: upgrade.in_use === "int8_convrot" ? t("Remove the old model?", "删除旧模型？") : t("Remove unused model files?", "删除没在使用的模型文件？")
        text: (upgrade.in_use === "int8_convrot" ? t("Removes the old model files FreeVideo no longer uses, about ", "将删除不再使用的旧模型文件，释放约 ")
                                                 : t("The model files FreeVideo does not use are removed, about ", "将删除 FreeVideo 没在使用的模型文件，释放约 ")) + bytes(upgrade.release_bytes || 0)
              + (upgrade.in_use === "int8_convrot" ? t(". The model in use, your videos and settings are not touched.", "。现在用的模型、视频和设置都不受影响。")
                                                   : t(". The model in use, your videos and settings are not touched.", "。正在使用的模型、视频和设置都不受影响。"))
        acceptText: t("Remove", "删除"); rejectText: t("Cancel", "取消"); destructive: true
        onAccepted: { releaseConfirm = false; backend.upgradeModel() }
        onRejected: releaseConfirm = false
    }
    FDialog {
        objectName: "closePendingDialog"; visible: closePending
        title: t("Pause and close?", "暂停并退出？")
        text: t("The current task will stop. Downloaded files and your setup are retained for next time.", "会停止当前任务，已下载文件和安装进度会保留，下次可以继续。")
        acceptText: t("Pause and close", "暂停并退出"); rejectText: t("Keep working", "继续处理"); destructive: true
        onAccepted: { closePending = false; exitAfterQuestions() }
        onRejected: closePending = false
    }
    FDialog {
        objectName: "stopEngineDialog"; visible: !!stopAsk
        title: t("Stop FreeVideo?", "停止 FreeVideo？")
        text: stopQuestion(stopAsk)
        acceptText: t("Stop", "停止"); rejectText: t("Cancel", "取消"); destructive: true
        onAccepted: { stopAsk = null; backend.action("stop-engine", false) }
        onRejected: stopAsk = null
    }
    FDialog {
        objectName: "closeChoiceDialog"; visible: closeChoice !== ""
        title: t("Close FreeVideo?", "关闭 FreeVideo？")
        text: closeChoice === "generating"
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
