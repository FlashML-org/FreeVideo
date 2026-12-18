import QtQuick
import QtQuick.Layouts

Rectangle {
    id: card
    default property alias contents: body.data
    property int padding: 24
    property alias spacing: body.spacing
    // Cards that come and go with state (not with the page) settle in.
    property bool reveal: false
    // First-install look: glass fill, thin light edge, soft shadow beneath.
    property bool glass: false
    implicitHeight: body.implicitHeight + padding * 2
    radius: theme.radiusMd; color: glass ? theme.glass : theme.surface; border.color: glass ? theme.glassEdge : theme.border
    Rectangle { visible: card.glass; z: -1; x: 0; y: 2; width: parent.width; height: parent.height; radius: parent.radius; color: theme.shadow; opacity: theme.lite ? 0.06 : 0.35 }
    Rectangle { visible: card.glass; z: -2; x: -2; y: 6; width: parent.width + 4; height: parent.height; radius: parent.radius + 2; color: theme.shadow; opacity: theme.lite ? 0.03 : 0.18 }
    transform: Translate { id: shift }
    onVisibleChanged: if (visible && reveal) appear.restart()
    ParallelAnimation {
        id: appear
        NumberAnimation { target: card; property: "opacity"; from: 0; to: 1; duration: 220; easing.type: Easing.OutCubic }
        NumberAnimation { target: shift; property: "y"; from: 6; to: 0; duration: 300; easing.type: Easing.OutCubic }
    }
    ColumnLayout { id: body; x: card.padding; y: card.padding; width: parent.width-card.padding*2; spacing: 16 }
}
