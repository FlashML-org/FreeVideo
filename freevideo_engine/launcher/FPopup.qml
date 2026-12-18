import QtQuick
import QtQuick.Controls.Basic

// Modal sheet shared by every launcher dialog.
Popup {
    anchors.centerIn: Overlay.overlay
    modal: true; focus: true; padding: 28
    background: Item {
        // Light only: eight faint layers make the soft drop shadow.
        Repeater {
            model: theme.lite ? 8 : 0
            Rectangle {
                anchors.fill: parent; anchors.margins: -(index + 1) * 2; anchors.topMargin: -(index + 1) * 2 + 4
                radius: theme.radiusLg + (index + 1) * 2; color: Qt.alpha(theme.text, 0.016)
            }
        }
        Rectangle { anchors.fill: parent; radius: theme.radiusLg; color: theme.canvas; border.color: theme.lite ? theme.glassEdge : theme.sheen }
    }
    Overlay.modal: Rectangle { color: theme.lite ? Qt.alpha(theme.text, 0.40) : theme.scrim }
    enter: Transition { ParallelAnimation {
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 160; easing.type: Easing.OutCubic }
        NumberAnimation { property: "scale"; from: 0.98; to: 1; duration: 200; easing.type: Easing.OutCubic } } }
    exit: Transition { ParallelAnimation {
        NumberAnimation { property: "opacity"; to: 0; duration: 130; easing.type: Easing.InCubic }
        NumberAnimation { property: "scale"; to: 0.98; duration: 130; easing.type: Easing.InCubic } } }
}
