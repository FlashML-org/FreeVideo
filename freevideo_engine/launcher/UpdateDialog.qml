// A new version: what is in it and how to get it. A part of Main.qml on its own: Qt takes far longer to compile one large file than several small ones.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

FPopup {
    visible: updateDialogWanted && !archivesDialog.visible && !s.update.moved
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
