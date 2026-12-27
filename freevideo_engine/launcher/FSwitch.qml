import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// A setting that is on or off: title and optional detail on the left, the
// switch on the right, as in a settings list. Consent stays an FCheck.
Switch {
    id: control
    property string detail: ""
    // Cannot be switched yet: the detail says what it needs first, and pressing the row goes there (asked).
    property bool unavailable: false
    signal asked()
    checkable: !unavailable
    onClicked: if (unavailable) asked()
    // Why the last change was not made, instead of the detail.
    property string failure: ""
    spacing: 16
    padding: 2; leftPadding: 0; rightPadding: 0
    hoverEnabled: true
    opacity: enabled ? 1 : 0.5
    indicator: Rectangle {
        opacity: control.unavailable ? 0.5 : 1
        x: control.width - width - control.rightPadding
        y: control.topPadding + (control.availableHeight - height) / 2
        implicitWidth: 38; implicitHeight: 22; radius: 11
        color: control.checked ? theme.accent : (theme.lite ? Qt.alpha(theme.text, 0.16) : theme.hover)
        border.width: control.checked ? 0 : 1; border.color: theme.sheen
        Behavior on color { ColorAnimation { duration: 140 } }
        Rectangle {
            width: 18; height: 18; radius: 9; y: 2
            x: control.checked ? parent.width - width - 2 : 2
            color: control.checked ? "#ffffff" : (theme.lite ? "#ffffff" : theme.text)
            border.width: (theme.lite && !control.checked) ? 1 : 0; border.color: theme.sheen
            Behavior on x { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
        }
        Rectangle {
            visible: control.visualFocus; anchors.fill: parent; anchors.margins: -3
            radius: 14; color: "transparent"; border.width: 2; border.color: theme.accentHover
        }
    }
    contentItem: ColumnLayout {
        spacing: 2
        FText { text: control.text; Layout.fillWidth: true; Layout.rightMargin: control.indicator.width + control.spacing; color: control.enabled && !control.unavailable ? theme.text : theme.disabled }
        FText { visible: !!text; text: control.failure || control.detail; font.pixelSize: theme.micro; color: control.failure ? theme.danger : control.unavailable ? (control.hovered ? theme.accentHover : theme.accent) : theme.muted; Layout.fillWidth: true; Layout.rightMargin: control.indicator.width + control.spacing }
    }
}
