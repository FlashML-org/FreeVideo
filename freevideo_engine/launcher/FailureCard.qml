// What went wrong, and what can be done about it. A part of Main.qml on its own: Qt takes far longer to compile one large file than several small ones.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

Rectangle {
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
