import QtQuick
import QtQuick.Layouts

// A number a person may set, in a card whose names stand in one column: its name, its box with the unit at the end, and under it why what was typed is none.
GridLayout {
    id: row
    property string key
    property string name
    // What stands in the empty box: how it is without a number.
    property string none
    property string unit: ""
    property real names: 0
    property int across: 2
    readonly property real nameWidth: label.implicitWidth
    Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 6; columns: across
    FText { id: label; text: row.name; color: theme.muted; font.pixelSize: theme.micro; verticalAlignment: Text.AlignVCenter; wrapMode: Text.NoWrap
            Layout.alignment: Qt.AlignTop; Layout.preferredWidth: row.across === 2 ? row.names : implicitWidth; Layout.preferredHeight: row.across === 2 ? field.height : implicitHeight }
    ColumnLayout {
        Layout.fillWidth: true; spacing: 6
        // Taken where it is left or with Return; what the person types stays when it is no such number.
        FField { id: field; objectName: row.key; readonly property bool refused: s.field_error.key === row.key; wrong: refused
                 Layout.fillWidth: true; value: refused ? undefined : s[row.key]; placeholderText: row.none; Accessible.name: row.name; rightPadding: row.unit ? unitText.width + 24 : 14
                 onEditingFinished: if (text !== s[row.key] || refused) backend.edit(row.key, text)
                 FText { id: unitText; objectName: row.key + "Unit"; visible: !!row.unit; text: row.unit; color: theme.muted; font.pixelSize: theme.micro
                         anchors.right: parent.right; anchors.rightMargin: 14; anchors.verticalCenter: parent.verticalCenter } }
        FText { objectName: row.key + "Said"; visible: field.refused; Layout.fillWidth: true; font.pixelSize: theme.micro; color: theme.danger; text: visible ? s.field_error.message : "" }
    }
}
