// What a model is and where it comes from. A part of Main.qml on its own: Qt takes far longer to compile one large file than several small ones.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

FPopup {
    objectName: "modelDialog"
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
