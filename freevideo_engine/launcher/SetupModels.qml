// The models step of the setup. A part of Main.qml on its own: Qt takes far longer to compile one large file than several small ones.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

ColumnLayout {
    property alias downloadModelsChoice: downloadModelsChoice
    property alias offlineImportCard: offlineImportCard
    property alias offlineImportLine: offlineImportLine
    property alias offlineImportNotice: offlineImportNotice
    property alias useFoldersChoice: useFoldersChoice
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
