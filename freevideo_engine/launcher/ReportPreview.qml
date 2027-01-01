// What a report holds, before it is saved. A part of Main.qml on its own: Qt takes far longer to compile one large file than several small ones.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

FPopup {
    objectName: "reportPreview"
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
