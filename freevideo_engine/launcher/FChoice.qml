import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Button {
    id: control
    property string detail: ""
    // The narrowest this choice can be without cutting a word in the middle: its widest word (title or the line under
    // it) plus the padding, the mark and the gap. Chinese and Japanese may break between any two characters.
    readonly property real neededWidth: Math.ceil(Math.max(widestWord(text, titleMetrics), widestWord(detail, detailMetrics)))
                                        + leftPadding + rightPadding + mark.width + contentItem.spacing
    function widestWord(words, metrics) {
        let widest = 0
        for (const word of String(words).match(/[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]|[^\s\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]+/g) || [])
            widest = Math.max(widest, metrics.advanceWidth(word))
        return widest
    }
    FontMetrics { id: titleMetrics; font: titleText.font }
    FontMetrics { id: detailMetrics; font: detailText.font }
    checkable: true
    autoExclusive: true
    implicitHeight: contentItem.implicitHeight + 32
    padding: 16
    hoverEnabled: true
    opacity: enabled ? 1 : 0.5
    contentItem: RowLayout {
        spacing: 12
        Rectangle {
            id: mark
            Layout.alignment: Qt.AlignTop; Layout.topMargin: 2
            width: 18; height: 18; radius: 9; color: "transparent"
            border.width: control.checked ? 5 : 1.5
            border.color: control.checked ? theme.accent : theme.disabled
            Behavior on border.width { NumberAnimation { duration: 120 } }
        }
        ColumnLayout {
            Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; spacing: 4
            FText { id: titleText; text: control.text; font.pixelSize: theme.strong; font.weight: Font.DemiBold; Layout.fillWidth: true }
            FText { id: detailText; text: control.detail; font.pixelSize: theme.micro; color: theme.muted; Layout.fillWidth: true }
        }
    }
    background: Rectangle {
        radius: theme.radiusMd; color: control.checked ? theme.accentSubtle : control.hovered ? theme.raised : theme.surface
        border.color: control.checked || control.activeFocus ? theme.accent : control.hovered ? theme.sheen : theme.border
        border.width: control.activeFocus && control.visualFocus ? 2 : 1
        Behavior on color { ColorAnimation { duration: 110 } }
    }
    Accessible.role: Accessible.RadioButton
    Accessible.name: text
    Accessible.description: detail
}
