import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Button {
    id: control
    property string detail: ""
    // Whether this choice reads well at half of its FChoiceRow (side by side with the other): its title on one line, no
    // word of the line under it cut in the middle, and that line, when it wraps, not ending on a line of only one or two
    // words (Chinese and Japanese: characters, a punctuation mark counting as one).
    readonly property real pairRoom: (parent && parent.pairRow ? (parent.width - parent.columnSpacing) / 2 : width)
                                     - leftPadding - rightPadding - mark.width - contentItem.spacing
    readonly property bool fitsInPair: pairRoom > 0 && titleMetrics.advanceWidth(text) <= pairRoom
                                       && widestUnit(detail, detailMetrics) <= pairRoom
                                       && !(detailWhole.lineCount > 1 && detailWhole.lineCount > detailShort.lineCount)
    readonly property var unitPattern: /[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]|[^\s\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]+/g
    function widestUnit(words, metrics) {
        let widest = 0
        for (const unit of String(words).match(unitPattern) || [])
            widest = Math.max(widest, metrics.advanceWidth(unit))
        return widest
    }
    // The text without its last two units: if that has fewer lines, those two units were a line of their own.
    function withoutLastTwo(words) {
        const starts = [], pattern = new RegExp(unitPattern.source, 'g')
        for (let found = pattern.exec(String(words)); found; found = pattern.exec(String(words))) starts.push(found.index)
        return starts.length > 2 ? String(words).slice(0, starts[starts.length - 2]).replace(/\s+$/, '') : String(words)
    }
    FText { id: detailWhole; visible: false; width: Math.max(1, control.pairRoom); text: control.detail; font: detailText.font }
    FText { id: detailShort; visible: false; width: Math.max(1, control.pairRoom); text: control.withoutLastTwo(control.detail); font: detailText.font }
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
