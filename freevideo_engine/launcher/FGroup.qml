import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// A titled group of settings rows. Put FDivider between rows.
// The title heads its card (16, half bold, text colour), so a group reads apart from the rows and notes inside it.
ColumnLayout {
    id: group
    default property alias contents: body.data
    property string title: ""
    property color fill: theme.glass
    // The card's inner padding (top and bottom, left and right) and the space between its rows.
    property int padY: 18
    property int padX: 16
    property int gap: 12
    // The space under the title, before the first row.
    property int headGap: 16
    // One that opens and closes: its title is pressed, and only that is seen while it is closed.
    property bool folds: false
    property bool open: !folds
    spacing: 0
    Rectangle {
        Layout.fillWidth: true; implicitHeight: group.padY + head.height + (group.open ? body.implicitHeight : 0) + group.padY
        radius: theme.radiusMd; color: group.fill; border.color: theme.glassEdge
        Item {
            id: head; visible: !!group.title; x: group.padX; y: group.padY; width: parent.width - 2 * group.padX
            height: visible ? headText.implicitHeight + (group.open ? group.headGap : 0) : 0
            FText { id: headText; objectName: "groupTitle"; width: parent.width - (group.folds ? 28 : 0)
                    text: group.title; font.pixelSize: theme.strong; font.weight: Font.DemiBold; color: theme.text }
            AbstractButton {
                id: foldKey; objectName: group.objectName + "Fold"; visible: group.folds; hoverEnabled: true
                x: -group.padX; y: -group.padY; width: parent.width + 2 * group.padX; height: headText.implicitHeight + 2 * group.padY
                Accessible.name: group.title; Accessible.role: Accessible.Button; Accessible.checkable: true; Accessible.checked: group.open
                onClicked: group.open = !group.open
                background: Rectangle { radius: theme.radiusMd; color: "transparent"; border.width: foldKey.visualFocus ? 2 : 0; border.color: theme.accentHover }
                FIcon { kind: "chevron-down"; width: 16; height: 16; weight: 2; ink: foldKey.hovered ? theme.text : theme.muted; rotation: group.open ? 180 : 0
                        x: parent.width - group.padX - width; y: (parent.height - height) / 2
                        Behavior on rotation { NumberAnimation { duration: 140 } } }
            }
        }
        ColumnLayout { id: body; visible: group.open; x: group.padX; y: group.padY + head.height; width: parent.width - 2 * group.padX; spacing: group.gap }
    }
}
