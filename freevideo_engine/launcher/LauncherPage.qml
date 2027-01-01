// The start page once FreeVideo is installed. A part of Main.qml on its own: Qt takes far longer to compile one large file than several small ones.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

ColumnLayout {
    property alias engineUpdate: engineUpdate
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
