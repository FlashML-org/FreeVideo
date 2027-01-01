import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// What each model takes on the disk, which quality levels use it, and the key that deletes it; or, with `others`, what else
// FreeVideo keeps there and the key that clears it. Every row is as tall as the next and has the same three columns in both
// lists: the words, the one thing that can be done, and the size at the right edge.
FGroup {
    id: files
    property var view: ({})
    property bool others: false
    // Of the other files only what can be cleaned up, or could not be.
    readonly property var rows: (others ? (view.others || []).filter(function(row) { return otherLines[row.kind] && (row.can === "delete" || row.state !== "here" || row.why === "elsewhere") }) : together(view.rows || [])) || []
    // What the program itself is made of cannot go: one row, the last, so that the sizes add up.
    function together(rows) {
        var kept = rows.filter(function(row) { return row.why !== "needed" }), needed = rows.filter(function(row) { return row.why === "needed" })
        return !needed.length ? kept : kept.concat([{id: "needed", kind: "needed", why: "needed", state: "here", can: null, bytes: needed.reduce(function(sum, row) { return sum + (row.bytes || 0) }, 0)}])
    }
    // The row whose Delete was pressed once: the second press deletes.
    property string asking: ""
    onAskingChanged: askedAt = Date.now()
    readonly property int doubleClick: Math.max(400, Application.styleHints.mouseDoubleClickInterval)
    property real askedAt: 0            // a double click is one press, not an answer to a question nobody has read
    signal act(string id, string action)

    fill: theme.surface; gap: 0
    // Pointing elsewhere takes the question back. The pointer is followed over the whole list: a row that scrolled away from
    // under it is not told that it left.
    property real rowHeight: 64
    function measure() {
        var most = 0
        for (var i = 0; i < lines.count; i++) if (lines.itemAt(i)) most = Math.max(most, lines.itemAt(i).textRoom)
        rowHeight = tall(most)
    }
    function tall(words) { return Math.max(64, Math.ceil(nameMetric.height + 3 + words + 24)) }
    TextMetrics { id: nameMetric; font.weight: Font.DemiBold; text: "Ag" }
    HoverHandler {
        onHoveredChanged: if (!hovered) files.asking = ""
        onPointChanged: { if (!files.asking || !hovered) return; var one = files.asking === every.all ? every : lines.of(files.asking); if (one && (function(y) { return y < one.y || y >= one.y + one.height })(one.parent.mapFromItem(files, point.position.x, point.position.y).y)) files.asking = "" }
    }
    onVisibleChanged: asking = ""
    readonly property string rowIds: rows.map(function(row) { return row.id }).join("\n")
    property var shownIds: rowIds ? rowIds.split("\n") : []
    onRowIdsChanged: { Qt.callLater(measure); shownIds = rowIds ? rowIds.split("\n") : []; if (asking && asking !== every.all && !of(asking).id) asking = "" }
    function of(id) { for (var i = 0; i < rows.length; i++) if (rows[i].id === id) return rows[i]; return ({}) }

    readonly property var levelWords: ({fast: t("Fast", "极速"), light: t("Light", "轻量"), medium: t("Medium", "标准"), high: t("High", "精细"), max: t("Max", "极致")})
    readonly property var kindWords: ({image: t("Image model", "图像模型"), prompt: t("Prompt enhancer model", "提示词增强模型"), voice: t("Dubbing model", "配音模型"), music: t("Music model", "配乐模型"),
                                       captions: t("Subtitle model", "字幕模型"), swap: t("Replace person model", "替换人物模型"), fast: t("Fast level model", "极速档模型"), lora: "LoRA",
                                       earlier: t("Older model files", "旧的模型文件"),
                                       partial: t("Unfinished downloads", "未完成的下载"), sources: t("Source files for step settings", "生成步数设置用的源文件"), needed: t("FreeVideo and shared parts", "FreeVideo 程序和共用部分"), downloads: t("Download cache", "下载缓存"), compiled: t("Compile cache", "编译缓存"), logs: t("Logs", "日志"),
                                       versions: t("Earlier versions", "旧版本程序"), temporary: t("Temporary files", "临时文件"),
                                       replaced: t("Files replaced by a repair", "修复时换下的文件"), decoder: t("Original decoder, already converted", "已转换的解码器原件"), usual: "MiniMax H3", part: t("Video model", "视频模型"), base: t("Video model", "视频模型")})
    // A level: ours by its name here, a person's own in quotation marks.
    readonly property var marks: ({de: ["„", "“"], es: ['"', '"'], "pt-BR": ['"', '"'], fr: ["«\u00a0", "\u00a0»"], ru: ["«", "»"], uk: ["«", "»"], "zh-Hant": ["「", "」"]})
    function levelName(level) { var pair = marks[uiLanguage] || ["“", "”"]; return levelWords[level.id] || (level.name ? pair[0] + level.name + pair[1] : "") }
    // The pieces that stand on a row and go with it.
    function piecesOf(row) { return ((row.used || {}).pieces || []).map(of).filter(function(piece) { return !!piece.id }).map(nameOf) }
    // What the list below knows of the same model: its own name, and the folder it lies in.
    function aboutOf(row) {
        if (row.place) return {name: row.name, place: row.place, own: true}
        if (others || !row.id) return null
        var key = row.kind === "usual" ? "video" : row.kind === "prompt" ? "prompt" : row.kind === "part" ? "video:" + row.id : row.kind !== "image" ? "" : row.id === "image-qwen" ? "qwen" : row.id === "image-moss" ? "" : "h3"
        var found = key ? win.modelRow(key) : null
        return found && found.state === "installed" && found.place ? found : null
    }
    // One that runs in a process of its own has its page, where it can be moved.
    function pageOf(row) { return !others && row.kind === "part" ? win.modelRow("video:" + row.id) : null }
    function nameOf(row) { return row.name || row.kind === "image" && (aboutOf(row) || {}).name || kindWords[row.kind] || t("Model", "模型") }
    // Said at the foot of the page when one is off the disk.
    function goneWords(row) {
        var about = {name: nameOf(row), size: gb(row.bytes || 0)}
        return otherLines[row.kind] ? t("{name} cleaned up, {size} freed", "已清理{name}，释放了 {size}", about)
                                    : t("{name} deleted, {size} freed", "已删除{name}，释放了 {size}", about).replace(/^(已删除|已刪除)(?=[A-Za-z0-9])/, "$1 ")
    }
    function words(names, pieces) {
        if (names.length > 3 && pieces) return t("Used by {a}, {b} and {n} other accelerations", "用于 {a}、{b}等 {all} 件加速", {a: names[0], b: names[1], n: names.length - 2, all: names.length}).replace(/([A-Za-z0-9])等/, "$1 等")
        if (names.length > 3) return t("Used by {a}, {b} and {n} more", "用于{a}、{b}等 {all} 档", {a: names[0], b: names[1], n: names.length - 2, all: names.length})
        // Chinese puts a space between its own words and a name in Latin letters.
        return t("Used by {names}", "用于{names}", {names: names.join(t(", ", "、"))}).replace(/^(用于|用於)(?=[A-Za-z0-9])/, "$1 ")
    }
    readonly property var otherLines: ({partial: t("Cleaned up, they start over", "清理后需从头下载"), downloads: t("Temporary files left by downloads", "下载时留下的临时文件"),
                                        compiled: t("The next start takes a little longer after it is cleaned up", "清理后，下一次启动会慢一些"), logs: t("Used to look into problems", "排查问题时使用"),
                                        versions: t("Cleaned up, going back needs a download", "清理后，退回时需重新下载"), temporary: t("Left by generating and installing", "生成和安装时留下的"),
                                        replaced: t("May include models you added yourself; check before deleting", "可能包含自己放进去的模型，请确认后删除"), decoder: t("Not needed to generate", "清理后不影响生成"),
                                        sources: t("May be downloaded again for a new number of steps", "换成新的步数时，可能需重新下载")})
    // The line under the name: why it stands there, or what stopped its deletion.
    function lineOf(row) {
        if (row.state === "waiting") return t("Will be deleted when generation ends", "生成结束后自动删除")
        if (row.kind === "earlier" && row.reason === "merged") return t("Contains merged LoRAs, so it was not deleted automatically", "包含融合过的 LoRA，未自动删除")
        if (row.kind === "earlier" && row.state === "failed")
            return row.reason === "in_use" ? t("Could not be deleted automatically: another program is using the files", "未能自动删除：文件正被其他程序使用")
                 : row.reason === "read_only" ? t("Could not be deleted automatically: the files are read-only", "未能自动删除：文件是只读的")
                 : row.reason === "no_permission" ? t("Could not be deleted automatically: no permission", "未能自动删除：没有删除权限")
                 : row.reason === "away" ? t("Could not be deleted automatically: this disk is not connected", "未能自动删除：这块硬盘没有连接") : t("Could not be deleted automatically", "未能自动删除")
        if (row.state === "failed")
            return row.reason === "read_only" ? t("Could not delete: the files are read-only", "未能删除：文件是只读的")
                 : row.reason === "no_permission" ? t("Could not delete: no permission to delete them", "未能删除：没有删除权限")
                 : row.reason === "in_use" ? t("Could not delete: another program is using them", "未能删除：文件正被其他程序使用")
                 : row.reason === "away" ? t("Could not delete: this disk is not connected", "未能删除：这块硬盘没有连接")
                 : row.reason === "changed" ? t("Not deleted: the files were changed and may be your own", "未删除：文件被改动过，可能是自己的文件")
                 : row.reason === "linked" ? t("Also used by another FreeVideo on this computer", "这台电脑上的另一份 FreeVideo 也在使用") : t("Could not delete", "未能删除")
        if (others && row.why !== "elsewhere") return otherLines[row.kind] || ""
        var model = pageOf(row)
        if (model && (model.said || model.moves || model.waiting)) return model.said || (model.moves ? win.movesWords(model) : t("Queued", "排队中"))
        if (row.why === "away") return t("This disk is not connected", "这块硬盘没有连接")
        if (row.why === "needed") return t("Needed to generate", "生成时需要")
        if (row.why === "elsewhere") return row.place ? t("In another folder: {place}", "在另一个文件夹里：{place}", {place: row.place}) : t("In another folder", "在另一个文件夹里")
        if (row.why === "reused") return t("Was here before FreeVideo; it is not deleted", "安装 FreeVideo 之前已有的文件，不会删除")
        // The model is one, and every level is made with it. What an earlier version wrote in one with it lies in its files.
        if (row.within) return t("Included in {name}", "已包含在 {name} 里", {name: nameOf(of("usual"))})
        if (row.why === "usual") return row.id === "usual" ? t("Used by every level", "所有档位都要用") : t("Used by default", "默认使用")
        if (row.why === "linked") return t("Also used by another FreeVideo on this computer", "这台电脑上的另一份 FreeVideo 也在使用")
        var used = row.used || {}
        if (piecesOf(row).length) return words(piecesOf(row), true)
        if (used.levels && used.levels.length) return words(used.levels.map(levelName))
        if (used.images) return t("Used to make images", "用于生成图片")
        if (row.kind === "fast") return words([levelWords.fast])
        if (["usual", "base", "piece"].indexOf(row.kind) >= 0) return t("Not used by any level", "没有档位在用")
        if (row.kind === "lora" && !(row.again > 0)) return t("Added by you", "自己添加的")
        return row.name ? kindWords[row.kind] || "" : ""
    }
    function levels0(row) { var names = (row.resets || []).map(levelName); return names.length ? words(names) : "" }
    function askOf(row) {
        if (others) return lineOf(row)
        // One that the person put there: nobody can fetch it again.
        if (row.kind === "lora" && !(row.again > 0)) return [levels0(row), t("You added this file; FreeVideo cannot download it again", "这是自己添加的文件，删除后不能从 FreeVideo 重新下载")].filter(Boolean).join(t("; ", "；"))
        var again = row.again > 0 ? t("Using it again needs a new download", "再用时需要重新下载") : "", levels = (row.resets || []).map(levelName), pieces = piecesOf(row)
        var along = pieces.length ? t("{names} will be deleted too", "{names} 会一起删除", {names: pieces.join(t(", ", "、"))}) : ""
        var back = !levels.length ? "" : levels.length > 3 ? t("{n} levels will switch back to the recommended acceleration", "{n} 档会换回推荐的加速", {n: levels.length})
                                     : t("{names} will switch back to the recommended acceleration", "{names} 会换回推荐的加速", {names: levels.join(t(", ", "、"))}).replace(/([”」\u4e00-\u9fff])\s(?=[\u4e00-\u9fff])/, "$1")
        if (along && back && levels.length > 3) back = back[0].toLowerCase() + back.slice(1)       // it goes on with the sentence
        if (row.now) return [again, t("Videos will then be made with MiniMax H3.", "之后会用 MiniMax H3 生成。")].filter(Boolean).join(uiLanguage.startsWith("zh") ? "。" : ". ")
        if (!levels.length && !pieces.length) return again || lineOf(row)
        var first = [along, back].filter(Boolean).join(t("; ", "；"))
        return again ? first + t("; using it again needs a new download", "，再用时需要重新下载") : first
    }
    // Both lists take their widths from the same words, so a column of one stands under the same column of the other.
    readonly property string delWord: others ? t("Clean up", "清理") : t("Delete", "删除")
    readonly property string sureWord: others ? t("Confirm clean up", "确认清理") : t("Confirm delete", "确认删除")
    readonly property real keyRoom: Math.ceil(Math.max(64, Math.max(keyMetric.advanceWidth(t("Delete", "删除")), keyMetric.advanceWidth(t("Clean up", "清理")), keyMetric.advanceWidth(t("Clean up all", "全部清理")),
                                                            keyMetric.advanceWidth(t("Cancel", "取消")), keyMetric.advanceWidth(t("Try again", "重试")), keyMetric.advanceWidth(t("Deleting…", "正在删除…")), keyMetric.advanceWidth(t("Cleaning…", "正在清理…")),
                                                            sureMetric.advanceWidth(t("Confirm delete", "确认删除")), sureMetric.advanceWidth(t("Confirm clean up", "确认清理"))) + 20))
    readonly property real keepRoom: Math.ceil(keyMetric.advanceWidth(t("Cancel", "取消")) + 20)
    function wide(key) { return Math.ceil(key.contentItem.implicitWidth) + 16 }
    readonly property real sizeRoom: Math.ceil(sizeMetric.advanceWidth("888.8\u00a0GB")) + 2
    FontMetrics { id: keyMetric; font.pixelSize: theme.micro + 1; font.weight: Font.Medium }
    FontMetrics { id: sureMetric; font.pixelSize: theme.micro + 1; font.weight: Font.DemiBold }
    FontMetrics { id: sizeMetric; font.pixelSize: theme.micro + 1 }

    GridLayout {
        // The sum stands beside the title, and under it where the two do not fit on one line.
        Layout.fillWidth: true; Layout.bottomMargin: 10; columnSpacing: 16; rowSpacing: 4
        // Counted from the words themselves against the room inside the card: a row's own width comes a pass late.
        columns: titleText.implicitWidth + (folderKey.visible ? folderKey.implicitWidth + head.spacing : 0) + head.spacing + sumText.implicitWidth + columnSpacing <= files.width - 2 * files.padX ? 2 : 1
        RowLayout {
            id: head; spacing: 12; Layout.fillWidth: true
            FText { id: titleText; objectName: files.others ? "otherFilesTitle" : "modelFilesTitle"; text: files.others ? t("Other files", "其他文件") : t("Model files", "模型文件"); font.pixelSize: theme.strong; font.weight: Font.DemiBold; wrapMode: Text.NoWrap }
            FButton { id: folderKey; objectName: "modelFilesFolder"; visible: !files.others && files.view.ready === true; text: t("Open folder", "打开文件夹"); flat: true; singleLine: true; font.pixelSize: theme.micro + 1; leftPadding: 8; rightPadding: 8
                      implicitWidth: contentItem.implicitWidth + 16; Layout.preferredHeight: 28; onClicked: backend.openModelFolder("") }
            Item { Layout.fillWidth: true }
        }
        FText { id: sumText; objectName: "modelFilesSum"; visible: files.view.ready === true && !files.others; color: theme.muted; font.pixelSize: theme.micro + 1; font.features: { "tnum": 1 }; wrapMode: Text.NoWrap; elide: Text.ElideRight
                Layout.maximumWidth: parent.width; Layout.alignment: parent.columns === 2 ? Qt.AlignRight | Qt.AlignVCenter : Qt.AlignLeft
                text: t("{size} in total · {free} free on the disk", "共 {size} · 磁盘可用 {free}", {size: gb(files.view.total || 0), free: gb(files.view.free || 0)}) }
    }
    FText { objectName: "modelFilesReading"; visible: files.view.ready !== true && !files.others; text: t("Checking…", "正在检查…"); color: theme.muted; font.pixelSize: theme.micro + 1; Layout.fillWidth: true; Layout.preferredHeight: 44; verticalAlignment: Text.AlignVCenter }
    Repeater {
        id: lines
        function of(id) { for (var i = 0; i < count; i++) if (itemAt(i) && itemAt(i).modelData === id) return itemAt(i); return null }
        model: files.shownIds
        delegate: FocusScope {
            id: one
            required property string modelData
            required property int index
            readonly property var row: files.of(modelData)
            readonly property bool sure: files.asking === modelData
            objectName: "modelFile-" + modelData
            // As tall as the others while it lies there. What it asks, waits for or could not do may take more lines: then it alone grows.
            readonly property bool resting: !sure && row.state === "here"
            readonly property real textRoom: resting && line.visible ? line.contentHeight : 0
            // In a narrow window the two keys leave the words no room to ask in: the question goes under the row, over its whole width.
            readonly property bool below: sure && width - files.keyRoom - files.keepRoom - files.sizeRoom - 48 < 260
            onTextRoomChanged: Qt.callLater(files.measure)
            Layout.fillWidth: true; implicitHeight: resting ? files.rowHeight : below ? files.rowHeight + ask.contentHeight + 4 : Math.max(files.rowHeight, files.tall(line.visible ? line.contentHeight : 0))
            readonly property var page: files.pageOf(row)
            opacity: row.why === "away" && !page ? 0.55 : 1
            FDivider { width: parent.width }
            // Pointing elsewhere, or Esc, takes the question back; so does leaving it with the keyboard.
            onActiveFocusChanged: if (!activeFocus && one.sure) files.asking = ""
            Keys.onEscapePressed: function(event) { if (one.sure) files.asking = ""; else event.accepted = false }
            FText { id: ask; objectName: "modelFileAsk-" + one.modelData; visible: one.below; text: one.below ? files.askOf(one.row) : ""; y: files.rowHeight - 6; width: parent.width; color: theme.muted; font.pixelSize: theme.micro }
            RowLayout {
                width: parent.width; y: 1; height: (one.below ? files.rowHeight : one.height) - 1; spacing: 16
                ColumnLayout {
                    Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 3
                    FText { objectName: "modelFileName-" + one.modelData; text: files.nameOf(one.row); font.weight: Font.DemiBold; Layout.fillWidth: true; wrapMode: Text.NoWrap; elide: Text.ElideRight; maximumLineCount: 1
                            HoverHandler { enabled: !!one.page; cursorShape: Qt.PointingHandCursor }
                            TapHandler { enabled: !!one.page && !one.sure; onTapped: line.open() } }
                    FText { id: line; objectName: "modelFileLine-" + one.modelData; visible: text !== "" && !one.below; text: one.sure ? files.askOf(one.row) : files.lineOf(one.row); Layout.fillWidth: true
                            color: one.page && !one.sure && one.row.state === "here" && win.saidInk(one.page) || (lineOver.hovered && opens ? theme.text : theme.muted); font.pixelSize: theme.micro; elide: Text.ElideRight; maximumLineCount: 4
                            // Of files that lie in a place of their own, the line opens that folder.
                            readonly property bool opens: !one.sure && !!(one.row.place || one.page)
                            font.underline: opens && (lineOver.hovered || activeFocus); activeFocusOnTab: opens
                            function open() { if (!opens) return; if (one.page) { win.modelConfirm = ""; win.modelOpen = one.page.key } else backend.openModelFolder(one.row.place) }
                            Keys.onReturnPressed: open()
                            Keys.onSpacePressed: open()
                            Accessible.role: opens ? Accessible.Button : Accessible.StaticText
                            HoverHandler { id: lineOver; cursorShape: line.opens ? Qt.PointingHandCursor : Qt.ArrowCursor }
                            TapHandler { enabled: line.opens; onTapped: line.open() }
                            FToolTip { text: line.text; delay: 300; visible: line.truncated && lineOver.hovered && !win.dialogShown } }
                }
                // One column for what can be done; the question opens to the left of its key. Where nothing can, the words have its room.
                Item {
                    readonly property bool empty: one.row.can !== "delete" && ["waiting", "deleting", "failed"].indexOf(one.row.state) < 0
                    Layout.preferredWidth: empty ? 0 : files.keyRoom + (one.sure ? files.keepRoom : 0); Layout.fillHeight: true
                    FText { objectName: "modelFileGoing-" + one.modelData; visible: one.row.state === "deleting"; anchors.fill: parent; text: files.others ? t("Cleaning…", "正在清理…") : t("Deleting…", "正在删除…"); color: theme.muted; font.pixelSize: theme.micro + 1
                            horizontalAlignment: Text.AlignRight; rightPadding: 8; verticalAlignment: Text.AlignVCenter; wrapMode: Text.NoWrap; elide: Text.ElideRight }
                    FButton {
                        objectName: "modelFileCancel-" + one.modelData; visible: one.sure; text: t("Cancel", "取消"); flat: true; singleLine: true; leftPadding: 8; rightPadding: 8; font.pixelSize: theme.micro + 1
                        width: files.wide(this); implicitWidth: width; height: 32; x: key.x - width - 4; y: key.y
                        onClicked: files.asking = ""
                    }
                    FButton {
                        id: key; objectName: "modelFileKey-" + one.modelData
                        readonly property bool waits: one.row.state === "waiting"
                        // With merged LoRAs in it only a person can say that it may go: that is no failure to try again.
                        readonly property bool failed: one.row.state === "failed" && one.row.reason !== "merged"
                        visible: waits || failed || one.row.can === "delete" && one.row.state !== "deleting"
                        // Held down, a key presses once.
                        Keys.onPressed: function(event) { event.accepted = event.isAutoRepeat }
                        Keys.onReleased: function(event) { event.accepted = event.isAutoRepeat }
                        focus: true; flat: true; singleLine: true; leftPadding: 8; rightPadding: 8; font.pixelSize: theme.micro + 1; danger: one.sure; font.weight: one.sure ? Font.DemiBold : Font.Medium
                        width: files.wide(this); implicitWidth: width; height: 32; x: parent.width - width; y: Math.round((files.rowHeight - 1 - height) / 2)       // under the pointer still when the row grows
                        readonly property bool plain: !files.others || one.row.kind === "replaced"      // "Delete", where nothing is made again
                        text: waits ? t("Cancel", "取消") : failed ? t("Try again", "重试") : plain ? one.sure ? t("Confirm delete", "确认删除") : t("Delete", "删除") : one.sure ? files.sureWord : files.delWord
                        // What is made again by itself needs no question.
                        readonly property bool asks: !files.others || ["versions", "replaced", "partial"].indexOf(one.row.kind) >= 0
                        Accessible.name: text + " · " + files.nameOf(one.row)
                        onClicked: {
                            if (waits) files.act(one.modelData, "keep")
                            else if (one.sure && Date.now() - files.askedAt < files.doubleClick) return
                            else if (failed || one.sure || !asks) { files.asking = ""; files.act(one.modelData, "delete") }
                            else { forceActiveFocus(); files.asking = one.modelData }
                        }
                    }
                }
                // Where it stands in every row, also when this one grows.
                Item {
                    Layout.preferredWidth: files.sizeRoom; Layout.fillHeight: true
                    FText { objectName: "modelFileSize-" + one.modelData; width: parent.width; y: Math.round((files.rowHeight - 1 - height) / 2); text: one.row.within || one.row.why === "away" && !one.row.bytes ? "" : gb(one.row.bytes || 0); font.pixelSize: theme.micro + 1; font.features: { "tnum": 1 }; wrapMode: Text.NoWrap; horizontalAlignment: Text.AlignRight }
                }
            }
        }
    }
    Item {
        // All of it at once, where there is more than one.
        readonly property var free: files.others ? files.rows.filter(function(row) { return row.can === "delete" && row.state === "here" && row.kind !== "replaced" }) : []
        id: every; objectName: "otherFilesAll"; visible: free.length > 1
        readonly property string all: "\nall"       // no row's id
        readonly property bool sure: files.asking === all
        onVisibleChanged: if (!visible && sure) files.asking = ""
        Layout.fillWidth: true; implicitHeight: files.rowHeight
        FDivider { width: parent.width }
        RowLayout {
            anchors.fill: parent; anchors.topMargin: 1; spacing: 16
            FText { text: t("All of the above", "以上全部"); font.weight: Font.DemiBold; Layout.fillWidth: true; wrapMode: Text.NoWrap; elide: Text.ElideRight; maximumLineCount: 1 }
            Item {
                Layout.preferredWidth: files.keyRoom + (every.sure ? files.keepRoom : 0); Layout.fillHeight: true
                FButton { objectName: "otherFilesAllCancel"; visible: every.sure; text: t("Cancel", "取消"); flat: true; singleLine: true; leftPadding: 8; rightPadding: 8; font.pixelSize: theme.micro + 1
                          width: files.wide(this); implicitWidth: width; height: 32; x: allKey.x - width - 4; y: allKey.y; onClicked: files.asking = "" }
                FButton { id: allKey; objectName: "otherFilesAllKey"; text: every.sure ? files.sureWord : t("Clean up all", "全部清理"); danger: every.sure; flat: true
                          Keys.onPressed: function(event) { event.accepted = event.isAutoRepeat }
                          Keys.onReleased: function(event) { event.accepted = event.isAutoRepeat }
                          singleLine: true; leftPadding: 8; rightPadding: 8; font.pixelSize: theme.micro + 1; font.weight: every.sure ? Font.DemiBold : Font.Medium
                          width: files.wide(this); implicitWidth: width; height: 32; x: parent.width - width; y: Math.round((files.rowHeight - 1 - height) / 2)
                          onClicked: { if (!every.sure) { forceActiveFocus(); files.asking = every.all; return } if (Date.now() - files.askedAt < files.doubleClick) return; files.asking = ""; every.free.forEach(function(row) { files.act(row.id, "delete") }) } }
            }
            // What all of it would free, where the other rows have their size.
            FText { objectName: "otherFilesFrees"; Layout.preferredWidth: files.sizeRoom; text: gb(every.free.reduce(function(sum, row) { return sum + (row.frees || 0) }, 0)); font.pixelSize: theme.micro + 1; font.features: { "tnum": 1 }; wrapMode: Text.NoWrap; horizontalAlignment: Text.AlignRight }
        }
    }
}
