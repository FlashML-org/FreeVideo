import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Button {
    id: control
    property string detail: ""
    // The line under the title is a chosen path: one line, its middle elided, in the text colour.
    property bool detailIsPath: false
    property color detailColor: detailIsPath ? theme.text : theme.muted
    property bool glass: false
    // Whether this choice reads well at half of its FChoiceRow (side by side with the other): its title on one line, no
    // word of the line under it cut in the middle, and that line, when it wraps, not ending on too short a line: one or two
    // characters in Chinese and Japanese (a punctuation mark counting as one), a single word in other languages.
    readonly property real pairRoom: (parent && parent.pairRow ? (parent.width - parent.columnSpacing * ((parent.across || 2) - 1)) / (parent.across || 2) : width)
                                     - leftPadding - rightPadding - mark.width - contentItem.spacing
    readonly property bool fitsInPair: pairRoom > 0 && titleMetrics.advanceWidth(text) <= pairRoom
                                       && (detailIsPath || widestUnit(detail, detailMetrics) <= pairRoom && !detailEndsShort)
    readonly property string cjkUnits: "\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef"
    readonly property var unitPattern: new RegExp("[" + cjkUnits + "]|[^\\s" + cjkUnits + "]+", "g")
    function widestUnit(words, metrics) {
        let widest = 0
        for (const unit of String(words).match(unitPattern) || [])
            widest = Math.max(widest, metrics.advanceWidth(unit))
        return widest
    }
    // The line under the title, laid out at half the row, ends on too short a line when the unit just before its last
    // one (Chinese or Japanese: its last two) sits on an earlier line. Units held together by a no-break space break as one,
    // so this asks the layout where each unit sits rather than taking units away.
    readonly property bool detailEndsShort: detailLayout.lineCount > 1 && detailLayout.width > 0 && endsShort(detailLayout.text)
    function endsShort(words) {
        const text = String(words), starts = [], pattern = new RegExp(unitPattern.source, 'g')
        let last = ''
        for (let found = pattern.exec(text); found; found = pattern.exec(text)) { starts.push(found.index); last = found[0] }
        const count = new RegExp("^[" + cjkUnits + "]$").test(last) ? 2 : 1
        if (starts.length <= count) return false
        return detailLayout.positionToRectangle(starts[starts.length - count - 1]).y < detailLayout.positionToRectangle(text.length).y
    }
    TextEdit { id: detailLayout; visible: false; readOnly: true; activeFocusOnPress: false; textFormat: TextEdit.PlainText; wrapMode: TextEdit.Wrap
               width: Math.max(1, control.pairRoom); text: control.detail; font: detailText.font }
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
            objectName: "choiceMark"
            Layout.alignment: Qt.AlignTop; Layout.topMargin: Math.round((titleText.contentHeight / titleText.lineCount - height) / 2)     // level with the title
            width: 18; height: 18; radius: 9; color: "transparent"
            border.width: control.checked ? 5 : 1.5
            border.color: control.checked ? theme.accent : theme.disabled
            Behavior on border.width { NumberAnimation { duration: 120 } }
        }
        ColumnLayout {
            Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; spacing: 4
            FText { id: titleText; objectName: "choiceTitle"; text: control.text; font.pixelSize: theme.strong; font.weight: Font.DemiBold; Layout.fillWidth: true }
            FText { id: detailText; text: control.detail; font.pixelSize: theme.micro; color: control.detailColor; Layout.fillWidth: true
                    elide: control.detailIsPath ? Text.ElideMiddle : Text.ElideNone; maximumLineCount: control.detailIsPath ? 1 : 1000 }
        }
    }
    background: Rectangle {
        radius: theme.radiusMd; color: control.checked ? (control.glass ? theme.accentGlass : theme.accentSubtle) : control.hovered ? theme.raised : (control.glass ? theme.glass : theme.surface)
        border.color: control.checked || control.activeFocus ? theme.accent : control.hovered ? theme.sheen : (control.glass ? theme.glassEdge : theme.border)
        Rectangle { visible: control.glass; z: -1; x: 0; y: 2; width: parent.width; height: parent.height; radius: parent.radius; color: theme.shadow; opacity: theme.lite ? 0.06 : 0.35 }
        border.width: control.activeFocus && control.visualFocus ? 2 : 1
        Behavior on color { ColorAnimation { duration: 110 } }
    }
    Accessible.role: Accessible.RadioButton
    Accessible.name: text
    Accessible.description: detail
}
