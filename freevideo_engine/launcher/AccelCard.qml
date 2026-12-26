import QtQuick
import QtQuick.Controls.Basic

// One piece of the wardrobe: its name, what it is for, and what it changes. A click or a drag puts it on.
Item {
    id: card
    property var row: ({})
    property var host
    readonly property var worn: host.layerOf(row.id)
    readonly property bool small: host.small
    readonly property bool on: !!worn           // the pyramid leads: this list comes a moment after it
    readonly property bool can: on || row.can
    readonly property bool off: on && worn && worn.removable
    readonly property bool gone: !off && row.own === true && !(worn && worn.used)     // added by the person: it may leave the list
    readonly property string title: worn ? worn.title : row.name
    readonly property real lacks: worn ? worn.bytes : row.bytes     // what is still to be fetched; the pyramid's rows are the newer ones
    readonly property string busy: lacks > 0 && host.coming(row.id) ? host.getting() : ""
    // What is really in use says so; one that is only chosen, or waits for a video to end, says that, and what is still to be fetched for it.
    readonly property string state1: !can ? host.why(row.why) : busy ? busy
        : on ? [worn && worn.used && host.installed && !host.toCome ? worn.note || t("In use", "正在使用") : t("Chosen", "已选"), lacks > 0 ? win.gb(lacks) : ""].filter(Boolean).join(" · ")
        : [host.apart(row), lacks > 0 ? win.gb(lacks) : ""].filter(Boolean).join(" · ")
    readonly property bool longer: small && !on && can && !busy && !!row.instead     // what comes with it has no room beside the name
    objectName: "accelPiece_" + row.id
    implicitHeight: words.implicitHeight + 26

    Rectangle {
        id: face
        anchors.fill: parent; radius: 16; clip: true; opacity: card.can ? 1 : .5
        color: card.on ? host.tone.pieceOn : hover.containsMouse && card.can ? host.tone.pieceOver : host.cardInk
        border.width: card.on || card.activeFocus ? 2 : 0; border.color: card.activeFocus && !card.on ? theme.accentHover : theme.accent
        scale: hover.pressed && card.can ? .98 : 1
        Behavior on color { ColorAnimation { duration: 120 } }
        Rectangle { visible: card.busy !== ""; x: 14; width: (parent.width - 28) * host.percent / 100; height: 3; radius: 1.5; anchors.bottom: parent.bottom; anchors.bottomMargin: 4; color: theme.accent }
    }
    Column {
        id: words
        x: 14; y: 14; width: parent.width - 28; spacing: 4
        Row {
            width: parent.width; spacing: 8
            FText { width: parent.width - (side.visible ? side.implicitWidth + 8 : 0); text: card.title; font.pixelSize: 15; font.weight: Font.Bold; color: card.can ? theme.text : host.offInk }
            FText { id: side; visible: card.small && !card.longer && text !== ""; text: card.state1; wrapMode: Text.NoWrap; font.pixelSize: 13; anchors.verticalCenter: parent.verticalCenter
                rightPadding: card.off || card.gone ? 26 : 0; color: !card.can ? host.offInk : card.on || card.busy ? theme.accent : card.row.delta < -1 ? host.tone.good : host.faintInk }
        }
        FText { width: parent.width; text: host.lineOf(card.row.line); visible: text !== ""; font.pixelSize: 13; color: card.can ? host.quietInk : host.offInk }
        Item { width: 1; height: 4; visible: !card.small }
        FText {
            width: parent.width - (card.off || card.gone ? 28 : 0); font.pixelSize: 13; visible: text !== ""
            text: card.small && !card.longer ? "" : card.state1
            font.weight: card.on ? Font.DemiBold : Font.Normal
            color: !card.can ? host.offInk : card.on || card.busy ? theme.accent : card.row.delta < -1 ? host.tone.good : host.faintInk
        }
    }
    activeFocusOnTab: can
    Accessible.role: Accessible.RadioButton; Accessible.name: title; Accessible.description: host.lineOf(row.line); Accessible.checked: on
    Accessible.onPressAction: act()
    Keys.onSpacePressed: act()
    Keys.onReturnPressed: act()
    Keys.onDeletePressed: if (off) host.takeOff(worn.key)
    function act() { if (!can) return; if (on) host.pick(worn.key); else host.putOn(row.id) }
    MouseArea {
        id: hover
        anchors.fill: parent; hoverEnabled: true; preventStealing: true; cursorShape: card.can ? Qt.PointingHandCursor : Qt.ArrowCursor
        onPressed: function(mouse) { if (card.can && !card.on) dragger.press(card.row.id, card.title, false, this, mouse) }
        onPositionChanged: function(mouse) { if (pressed) dragger.follow(this, mouse) }
        onReleased: if (!dragger.drop() && containsMouse) card.act()
        onCanceled: dragger.cancel()
    }
    Button {
        id: take
        visible: card.off || card.gone; objectName: "accelCross_" + card.row.id; width: 28; height: 28; padding: 0; hoverEnabled: true
        anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: 8
        background: Rectangle { radius: 14; color: take.hovered ? host.tone.takeOver : host.tone.take; border.width: take.visualFocus ? 2 : 0; border.color: theme.accentHover }
        contentItem: Item { AccelGlyph { anchors.centerIn: parent; size: 14; path: "M7 7l10 10M17 7 7 17"; ink: take.hovered ? "white" : host.tone.soft } }
        Accessible.name: card.gone ? t("Remove {piece} from the list", "从列表移除 {piece}", {piece: card.title}) : t("Take off {piece}", "拿掉 {piece}", {piece: card.title})
        onClicked: card.gone ? accel.dropAdded(card.row.id) : card.host.takeOff(card.worn.key)
        FToolTip { visible: take.hovered; text: card.gone ? t("Remove from the list", "从列表移除") : t("Take off", "拿掉") }
    }
}
