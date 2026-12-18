import QtQuick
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
    spacing: 0
    Rectangle {
        Layout.fillWidth: true; implicitHeight: group.padY + head.height + body.implicitHeight + group.padY
        radius: theme.radiusMd; color: group.fill; border.color: theme.glassEdge
        Item {
            id: head; visible: !!group.title; x: group.padX; y: group.padY; width: parent.width - 2 * group.padX
            height: visible ? headText.implicitHeight + group.headGap : 0
            FText { id: headText; objectName: "groupTitle"; width: parent.width
                    text: group.title; font.pixelSize: theme.strong; font.weight: Font.DemiBold; color: theme.text }
        }
        ColumnLayout { id: body; x: group.padX; y: group.padY + head.height; width: parent.width - 2 * group.padX; spacing: group.gap }
    }
}
