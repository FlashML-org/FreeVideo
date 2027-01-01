// The models page: what is installed, what can be, and one page per model. A part of Main.qml on its own: Qt takes far longer to compile one large file than several small ones.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

Item {
    property alias modelsImportFailure: modelsImportFailure
    property alias modelsImportLine: modelsImportLine
    property alias modelsImportNotice: modelsImportNotice
    property alias modelsScroll: modelsScroll
    // The models page: what is installed, what can be, and one page per model.
    objectName: "modelsPane";   // not "modelsPage", the setup flow's models step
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
        readonly property bool moves: !!m.moves
        readonly property bool busy: moves || m.state === "downloading" || m.state === "removing" || m.state === "checking"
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
                Layout.fillWidth: true; Layout.minimumWidth: 80; spacing: 5
                RowLayout { spacing: 8; Layout.fillWidth: true
                    FText { text: rg.m.name; font.pixelSize: 15; font.weight: Font.DemiBold; wrapMode: Text.NoWrap; elide: Text.ElideRight; Layout.maximumWidth: Math.ceil(implicitWidth); Layout.fillWidth: true; lineHeight: 1; Layout.preferredHeight: 20; verticalAlignment: Text.AlignVCenter
                            HoverHandler { id: nameHover } FToolTip { objectName: "modelNameTip"; text: rg.m.name; visible: nameHover.hovered && parent.truncated && !win.dialogShown } }
                    ModelChip { visible: rg.width >= 480; word: win.kindWord(rg.m) }
                    Item { Layout.fillWidth: true; visible: rg.width >= 480 } }
                FText { visible: text !== ""; Layout.fillWidth: true; elide: Text.ElideRight; font.family: theme.mono; font.pixelSize: theme.micro; color: win.saidInk(rg.m) || (win.modelStopped(rg.m) ? theme.danger : theme.muted); wrapMode: Text.NoWrap; text: win.modelSize(rg.m); objectName: "modelLine-" + rg.key
                        HoverHandler { id: lineHover } FToolTip { text: parent.text; visible: lineHover.hovered && parent.truncated && !win.dialogShown } }
            }
            ColumnLayout {
                // Downloading: time left and the percentage over one bar, just left of the key.
                visible: rg.busy
                readonly property int w: rg.width >= 480 ? 168 : 96; Layout.preferredWidth: w; Layout.maximumWidth: w; Layout.minimumWidth: w; spacing: 6
                RowLayout { Layout.fillWidth: true
                    FText { text: rg.moves ? "" : rg.m.state === "downloading" ? win.modelEta(rg.m) : rg.m.state === "removing" ? t("Removing", "正在删除") : t("Checking", "正在检查")
                            font.pixelSize: theme.micro; font.weight: Font.Medium; color: theme.accent }
                    Item { Layout.fillWidth: true }
                    FText { visible: rg.moves || rg.m.state === "downloading"; text: win.modelPct(rg.moves ? rg.m.moves : rg.m) + "%"; font.pixelSize: theme.micro; color: theme.muted; font.features: { "tnum": 1 } } }
                FMeter { Layout.fillWidth: true; active: true; fraction: rg.moves ? Math.min(1, rg.m.moves.done / Math.max(1, rg.m.moves.bytes)) : rg.m.state === "downloading" ? Math.min(1, rg.m.done / Math.max(1, rg.m.bytes)) : -1 }
            }
            // It stops at once: what is here stays, and the download goes on from it.
            FButton { visible: rg.m.state === "downloading"; objectName: "modelCancel-" + rg.key; singleLine: true; font.weight: Font.Normal
                      leftPadding: 8; rightPadding: 8; Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                      text: t("Pause", "暂停"); onClicked: backend.modelAction(rg.key, "cancel") }
            FButton { visible: rg.moves; objectName: "modelStay-" + rg.key; singleLine: true; font.weight: Font.Normal
                      leftPadding: 8; rightPadding: 8; Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                      text: t("Cancel", "取消"); onClicked: backend.modelAction(rg.key, "stay") }
            FText { visible: rg.m.waiting === true; objectName: "modelWaits-" + rg.key; font.pixelSize: theme.micro; color: theme.muted; wrapMode: Text.NoWrap; text: t("Queued", "排队中") }
            FButton { visible: rg.m.waiting === true; objectName: "modelUnqueue-" + rg.key; singleLine: true; font.weight: Font.Normal
                      leftPadding: 8; rightPadding: 8; Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                      text: t("Cancel", "取消"); onClicked: backend.modelAction(rg.key, rg.m.said === "" && rg.m.state === "installed" ? "stay" : "cancel") }
            FButton { visible: (rg.m.state === "missing" || rg.m.state === "paused") && rg.m.waiting !== true && !rg.moves; objectName: "modelInstall-" + rg.key
                      outline: true; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                      text: win.modelStart(rg.m)
                      enabled: win.modelStarts(rg.m); onClicked: win.startModel(rg.m) }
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
        readonly property bool moves: !!m && !!m.moves
        readonly property var counts: moves ? m.moves : m            // what its bar is of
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
            FText { text: modelPage.m ? modelPage.m.name : ""; font.pixelSize: 26; font.weight: Font.DemiBold; lineHeight: 1; Layout.rightMargin: -8
                    Layout.fillWidth: true; Layout.maximumWidth: Math.ceil(implicitWidth); wrapMode: Text.NoWrap; elide: Text.ElideRight }
            ModelChip { visible: modelPage.width >= 560; word: modelPage.m ? win.kindWord(modelPage.m) : "" }
            Item { Layout.fillWidth: true }
            Rectangle {
                objectName: "modelStateTag"; visible: !!modelPage.m && modelPage.m.state !== "downloading" && !win.modelStopped(modelPage.m) && !modelPage.moves && !modelPage.m.said
                implicitWidth: tagRow.implicitWidth + 22; implicitHeight: 24; radius: 12
                readonly property color tone: modelPage.m && modelPage.m.state === "installed" ? theme.success : theme.muted
                color: Qt.alpha(tone, 0.13); border.color: Qt.alpha(tone, 0.28)
                Row { id: tagRow; anchors.centerIn: parent; spacing: 6
                    Rectangle { width: 6; height: 6; radius: 3; color: parent.parent.tone; anchors.verticalCenter: parent.verticalCenter }
                    FText { font.pixelSize: theme.micro; font.weight: Font.Medium; color: parent.parent.tone; lineHeight: 1
                            text: !modelPage.m ? "" : modelPage.m.waiting === true ? t("Queued", "排队中") : modelPage.m.state === "installed" ? t("Installed", "已安装")
                                  : modelPage.m.state === "paused" ? t("Paused", "已暂停") : modelPage.m.state === "removing" ? t("Removing", "正在删除") : t("Not installed", "未安装") } }
            }
            // The same key as in its row of the list.
            FButton { objectName: "modelCancelTop"; visible: !!modelPage.m && (modelPage.m.state === "downloading" || modelPage.m.waiting === true || modelPage.moves); singleLine: true; leftPadding: 8; rightPadding: 8; font.weight: Font.Normal
                      Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                      text: modelPage.m && (modelPage.m.waiting === true || modelPage.moves) ? t("Cancel", "取消") : t("Pause", "暂停")
                      onClicked: backend.modelAction(win.modelOpen, modelPage.moves || modelPage.m.state === "installed" ? "stay" : "cancel") }
            FButton { objectName: "modelStartTop"; visible: !!modelPage.m && (modelPage.m.state === "missing" || modelPage.m.state === "paused" || !!modelPage.m.said_key) && modelPage.m.waiting !== true && !modelPage.moves
                      outline: true; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredWidth: Math.max(72, contentItem.implicitWidth + 16); Layout.preferredHeight: 32
                      text: win.modelStart(modelPage.m); enabled: win.modelStarts(modelPage.m); onClicked: if (modelPage.m.said_key) backend.modelAction(win.modelOpen, modelPage.m.said_key); else win.startModel(modelPage.m) }
        }
        FText { objectName: "modelStopped"; visible: win.modelStopped(modelPage.m) || !!modelPage.m && !!modelPage.m.said; Layout.fillWidth: true; wrapMode: Text.WordWrap; color: win.saidInk(modelPage.m) || theme.danger; font.weight: Font.Normal
                text: visible ? modelPage.m.said || modelPage.m.failure : "" }
        FGroup {
            // Downloading: state and sizes left, speed, time and percent right, one bar; then a row per component.
            objectName: "modelProgress"; fill: theme.surface; padX: 20; padY: 16; gap: 8
            visible: !!modelPage.m && (modelPage.m.state === "downloading" || modelPage.moves); Layout.fillWidth: true; Layout.topMargin: 13
            RowLayout { Layout.fillWidth: true; spacing: 12
                HoverHandler { id: modelWordsHover }
                FText { text: modelPage.moves ? win.movesWords(modelPage.m) : t("Downloading", "下载中"); font.weight: Font.Medium; color: theme.accent }
                FText { visible: !modelPage.moves; text: modelPage.m ? gb(modelPage.m.done) + " / " + gb(modelPage.m.bytes) : ""; font.weight: Font.Normal }
                Item { Layout.fillWidth: true }
                FText { visible: !!modelPage.m && modelPage.m.rate > 0; font.pixelSize: theme.micro; color: theme.muted; font.weight: Font.Normal
                        // In a narrow window the time left alone: both would push the percentage off the card.
                        text: modelPage.m ? [modelPage.width >= 560 || !(modelPage.m.left > 0) ? gb(modelPage.m.rate) + "/s" : "", modelPage.m.left > 0 ? win.modelEta(modelPage.m) : ""].filter(Boolean).join(" · ") : "" }
                FText { text: modelPage.counts ? win.modelPct(modelPage.counts) + "%" : ""; font.weight: Font.Normal; font.features: { "tnum": 1 } } }
            FMeter { Layout.fillWidth: true; active: true; fraction: modelPage.counts && modelPage.counts.bytes > 0 ? Math.min(1, modelPage.counts.done / modelPage.counts.bytes) : -1
                HoverHandler { id: modelMeterHover; margin: 10 }
                FToolTip { objectName: "modelDownloadTip"; y: parent.height + 8; text: win.downloadGoesOn
                           visible: parent.visible && !modelPage.moves && (modelWordsHover.hovered || modelMeterHover.hovered) && !win.dialogShown } }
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
                FText { text: t("Install location", "安装位置"); font.weight: Font.Normal; color: theme.muted; Layout.alignment: Qt.AlignVCenter; Layout.preferredHeight: 32; verticalAlignment: Text.AlignVCenter; lineHeight: 1 }
                FText { Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.alignment: Qt.AlignVCenter; Layout.preferredHeight: 32; verticalAlignment: Text.AlignVCenter; lineHeight: 1; horizontalAlignment: Text.AlignRight; elide: Text.ElideMiddle; font.weight: Font.Normal; topPadding: 2; text: modelPage.m ? modelPage.m.place || "" : "" }
                FButton { text: t("Show in folder", "在文件夹中显示"); flat: true; singleLine: true; font.weight: Font.Normal; font.pixelSize: 13; leftPadding: 0; rightPadding: 0; implicitWidth: contentItem.implicitWidth; Layout.minimumWidth: contentItem.implicitWidth; Layout.fillWidth: false; Layout.preferredHeight: 32
                          onClicked: backend.openModelFolder(modelPage.m ? modelPage.m.folder || modelPage.m.place || "" : "") }
                FButton { objectName: "modelMove"; visible: !!modelPage.m && modelPage.m.places === true && (modelPage.m.state === "installed" || modelPage.m.state === "paused") && !modelPage.moves && !modelPage.m.gone && modelPage.m.waiting !== true
                          text: t("Change…", "更改…"); flat: true; singleLine: true; font.weight: Font.Normal; font.pixelSize: 13; leftPadding: 0; rightPadding: 0; implicitWidth: contentItem.implicitWidth; Layout.minimumWidth: contentItem.implicitWidth; Layout.fillWidth: false; Layout.preferredHeight: 32
                          enabled: !modelPage.m || modelPage.m.can_act !== false; onClicked: placeDialog.show(modelPage.m, true) } }
            RowLayout { objectName: "modelDiskRow"; visible: win.modelDisk(modelPage.m) !== ""; Layout.fillWidth: true; spacing: 16
                FText { text: t("Disk space", "占用空间"); font.weight: Font.Normal; color: theme.muted; Layout.alignment: Qt.AlignVCenter; Layout.preferredHeight: 32; verticalAlignment: Text.AlignVCenter; lineHeight: 1 }
                FText { objectName: "modelDiskText"; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.alignment: Qt.AlignVCenter; Layout.preferredHeight: 32; verticalAlignment: Text.AlignVCenter; lineHeight: 1; horizontalAlignment: Text.AlignRight; font.weight: Font.Normal; text: win.modelDisk(modelPage.m) } }
        }
        ColumnLayout {
            // The model's licence, quiet, under the words of the card; at the other end of its line, where it can be removed, one
            // danger key. Its question and what it frees come first, on a line of their own.
            visible: !!modelPage.m && (modelPage.m.removable || !!modelPage.m.licence); Layout.fillWidth: true; Layout.topMargin: -8; spacing: 12
            FText { visible: modelPage.askRemove; objectName: "modelRemoveAsk"; font.weight: Font.Normal; Layout.fillWidth: true; wrapMode: Text.WordWrap; horizontalAlignment: Text.AlignRight; color: theme.muted
                    text: (modelPage.preview.replacement ? t("This frees {size}; you will need to download it again to use it. Image view will use {name}.", "将释放 {size}，以后使用需要重新下载。图像视图将改用 {name}。", {size: gb(modelPage.preview.bytes || 0), name: modelPage.preview.replacement})
                                                         : t("This frees {size}; you will need to download it again to use it.", "将释放 {size}，以后使用需要重新下载。", {size: gb(modelPage.preview.bytes || 0)})) }
            RowLayout { objectName: "modelFoot"; Layout.fillWidth: true; Layout.preferredHeight: 32; spacing: 12
                AbstractButton {
                    id: modelLicence; objectName: "modelLicence"; visible: !!modelPage.m && !!modelPage.m.licence; hoverEnabled: true
                    Layout.leftMargin: 20; Layout.preferredHeight: 28; Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.maximumWidth: Math.ceil(implicitWidth); Layout.alignment: Qt.AlignVCenter
                    text: !modelPage.m ? "" : modelPage.m.licences > 1 ? t("{name} and {n} more", "{name}等 {all} 份", {name: modelPage.m.licence, n: modelPage.m.licences - 1, all: modelPage.m.licences}) : modelPage.m.licence || ""
                    onClicked: { licensesOf = backend.modelLicences(modelPage.m.key); licensesAt = ""; licensesOpen = true }
                    contentItem: FText { objectName: "modelLicenceText"; text: modelLicence.text; font.pixelSize: 12; font.weight: Font.Normal; lineHeight: 1; elide: Text.ElideMiddle; verticalAlignment: Text.AlignVCenter
                                         color: modelLicence.hovered ? theme.text : theme.muted; font.underline: modelLicence.hovered }
                    background: Rectangle { x: -6; width: parent.width + 12; radius: theme.radiusSm; color: "transparent"; border.width: modelLicence.visualFocus ? 2 : 0; border.color: theme.accentHover }
                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                    FToolTip { y: parent.height + 4; text: modelLicence.text; visible: modelLicence.hovered && modelLicence.contentItem.truncated && !win.dialogShown }
                    Accessible.role: Accessible.Link; Accessible.name: text
                }
                Item { Layout.fillWidth: true }
                FButton { visible: modelPage.askRemove; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredHeight: 32; text: t("Keep", "保留"); onClicked: win.modelConfirm = "" }
                FButton { objectName: "modelRemove"; visible: !!modelPage.m && modelPage.m.removable; danger: true; singleLine: true; leftPadding: 8; rightPadding: 8; Layout.preferredHeight: 32; implicitWidth: Math.max(84, contentItem.implicitWidth + 16)
                          font.weight: Font.Normal; font.pixelSize: 13; enabled: !modelPage.m || modelPage.m.can_act !== false
                          text: modelPage.askRemove ? t("Delete now", "确认删除") : t("Delete model", "删除模型")
                          onClicked: { if (modelPage.askRemove) { win.modelConfirm = ""; win.modelOpen = ""; backend.modelAction(modelPage.m.key, "remove") } else win.modelConfirm = "remove:" + win.modelOpen } }
            }
        }

        Item { Layout.fillHeight: true }
    }
}
