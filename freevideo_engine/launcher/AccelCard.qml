import QtQuick
import QtQuick.Controls.Basic

// One row of the wardrobe, as high as every other: a name, the numbers of steps it is made for, and at the end what is still to be
// fetched, or that it is in use. A click on the row puts on what it has first, a click on a number that one; both can be dragged.
// What it is for is said below the list, of the chosen one alone.
Item {
    id: card
    property var rows: []                   // the pieces of one maker, a number of steps each; elsewhere the one piece
    property var host
    readonly property var none: ({id: "", name: "", here: [], places: [], can: false, bytes: 0})
    function wornOf(row) { return host.layerOf(row.id) }
    // Attention may have one piece in each of its two places: only the one in the place that is being chosen for is lit.
    function isOn(row) { if (host.wished && host.rowsHave(host.wished)) return row.id === host.wished; var worn = wornOf(row); return !!worn && (!host.spot || worn.slots.indexOf(host.spot) >= 0) }           // the pyramid leads: this list comes a moment after it
    function canBe(row) { return !!wornOf(row) || row.can }
    // The one the row speaks for: what is on, else what is in use, else the one that keeps this level's way of making, else the first that can be put on.
    readonly property var row: rows.filter(isOn)[0] || rows.filter(function(one) { return one.used === true })[0] || rows.filter(function(one) { return one.meant === true && canBe(one) })[0] || rows.filter(canBe)[0] || rows[0] || none
    readonly property var worn: wornOf(row)
    readonly property bool on: isOn(row)
    readonly property bool can: canBe(row)
    readonly property bool off: on && worn && worn.removable
    readonly property bool lost: host.isLost(row.id)            // its file is not there: where it is on, the pyramid says so
    readonly property bool lit: on && !lost
    readonly property bool gone: !off && row.own === true && !(worn && (worn.used || lost && host.apply.same))     // added by the person: it may leave the list
    // The one way of sampling of another model is told by its steps, those the person set where it is on.
    readonly property bool bare: host.unnamed === row.id && !!row.steps
    readonly property bool steps: row.steps !== undefined && row.steps !== null && can && !bare
    readonly property string title: bare ? t("{a} steps", "{a} 步", {a: (on && worn ? host.setting(worn, "steps") : 0) || row.steps}) : host.called(row.name) || ""
    readonly property real lacks: host.toFetch(row)
    readonly property bool busy: (lacks > 0 || row.bytes > 0) && host.coming(row.id)
    // What videos are made with now says so, also while another one is chosen.
    readonly property bool inUse: host.installed && !host.toCome && !lost && (worn ? worn.used === true : row.used === true) || soon
    // Just pressed, with nothing to fetch: it is in use as soon as the page answers, so the row says so with the name on the pyramid.
    readonly property bool soon: lit && lacks === 0 && host.wished === row.id && host.installed && !host.waiting && !host.tower.some(function(one) { return one.bytes > 0 })
    readonly property bool placed: !!worn && worn.note !== "" && (!on || !host.spot)         // which of the two places it is in is said
    readonly property string against: row.why === "against" ? host.whyNot(row) : ""      // said once below the list, and under the pointer
    // It is on and keeps the set from being used: its row says why, as the line by the key does.
    readonly property string hitch: on && !lost ? host.hitchOf(row.id) : ""
    readonly property string state1: against !== "" ? "" : hitch !== "" ? hitch : !can ? host.whyNot(row) : lost ? worn ? "" : t("File missing", "文件不在了") : busy ? host.percent + "%"
        : placed ? worn.slots[0] === "attention_window" ? t("Used for Local", "用在局部") : t("Used for Global", "用在全局")
        : lit ? inUse ? t("In use", "使用中") : t("Selected", "已选") : host.lasts(row)      // what there is to download is said on the key alone
    readonly property color ink1: !can || hitch !== "" ? host.offInk : lost ? host.quietInk : lit || busy ? theme.accent : inUse || placed ? host.quietInk : host.faintInk
    readonly property string full: [title, steps ? t("{a} steps", "{a} 步", {a: row.steps}) : ""].filter(Boolean).join(" ")
    objectName: "accelPiece_" + row.id
    implicitHeight: host.cardHigh

    Rectangle {
        id: face
        anchors.fill: parent; radius: 14; clip: true
        color: card.lit ? host.tone.pieceOn : hover.containsMouse && card.can ? host.tone.pieceOver : host.cardInk
        border.width: card.activeFocus ? 2 : 0; border.color: theme.accentHover
        Behavior on color { ColorAnimation { duration: 120 } }
        Rectangle { visible: card.busy; x: 14; width: (parent.width - 28) * host.percent / 100; height: 3; radius: 1.5; anchors.bottom: parent.bottom; anchors.bottomMargin: 4; color: theme.accent }
    }
    MouseArea {
        id: hover
        anchors.fill: parent; hoverEnabled: true; preventStealing: true; cursorShape: card.can ? Qt.PointingHandCursor : Qt.ArrowCursor
        onPressed: function(mouse) { if (card.can && !card.on) card.hold(card.row, this, mouse) }
        onPositionChanged: function(mouse) { if (pressed) dragger.follow(this, mouse) }
        onReleased: if (!dragger.drop() && containsMouse) card.act(card.row)
        onCanceled: dragger.cancel()
    }
    // Three columns: the name, the steps where this kind has any, and the end of the row.
    readonly property real stepsAt: host.stepsAt
    readonly property real endAt: steps ? cells.x + cells.width + 8 : 0
    FText {
        id: name
        objectName: "accelRowName"
        x: 14; anchors.verticalCenter: parent.verticalCenter; wrapMode: Text.NoWrap; elide: Text.ElideRight; font.pixelSize: 15; font.weight: Font.DemiBold; lineHeight: 1
        width: Math.min(implicitWidth, (card.steps ? card.stepsAt - 6 : ending.x - 8) - x)
        text: card.title; color: card.can ? theme.text : host.offInk
    }
    FText {
        objectName: "accelUsual"
        visible: card.can && card.rows.some(function(one) { return one.recommended === true }) && x + implicitWidth <= (card.steps ? card.stepsAt - 4 : ending.x - 8)      // the word is whole, or left out
        x: name.x + name.width + 8; anchors.baseline: name.baseline; wrapMode: Text.NoWrap; font.pixelSize: 12; lineHeight: 1; color: theme.accent
        text: t("Recommended", "推荐")
    }
    Row {
        id: cells
        x: card.stepsAt; anchors.verticalCenter: parent.verticalCenter; spacing: host.small ? 4 : 6; visible: card.steps
        Repeater {
            model: card.steps ? card.rows.length : 0
            Item {
                id: cell
                required property int index
                readonly property var row: card.rows[index] || card.none
                readonly property bool can: card.canBe(row)
                readonly property bool on: card.isOn(row) && !card.lost
                // The only one of its maker, with steps the person set: those are what is on.
                readonly property int count: { var own = on && alone ? host.setting(card.worn || {params: []}, "steps") : undefined; return own === undefined ? row.steps : own }
                readonly property bool alone: card.rows.length < 2          // the row itself is its key
                objectName: "accelStep_" + row.id
                width: Math.max(host.small ? 28 : 46, count.implicitWidth + 12); height: 30; opacity: can ? 1 : .5
                activeFocusOnTab: can && !alone
                Accessible.ignored: alone
                Accessible.role: Accessible.RadioButton; Accessible.name: card.title + " " + t("{a} steps", "{a} 步", {a: row.steps}); Accessible.checked: on
                Accessible.onPressAction: card.act(row)
                Keys.onSpacePressed: card.act(row)
                Keys.onReturnPressed: card.act(row)
                Rectangle { anchors.fill: parent; radius: 9; color: cell.on ? theme.accent : over.containsMouse && cell.can ? host.tone.wellOver : host.tone.stepWell; border.width: cell.activeFocus ? 2 : theme.lite && !cell.on ? 1 : 0; border.color: cell.activeFocus ? theme.accentHover : host.tone.fieldEdge }
                FText { id: count; anchors.centerIn: parent; wrapMode: Text.NoWrap; lineHeight: 1; font.pixelSize: 13; font.weight: Font.DemiBold; color: cell.on ? host.tone.goInk : cell.can ? host.tone.soft : host.offInk
                    text: host.stepWords ? t("{a} steps", "{a} 步", {a: cell.count}) : cell.count }
                MouseArea {
                    id: over
                    anchors.fill: parent; hoverEnabled: true; preventStealing: true; cursorShape: cell.can ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onPressed: function(mouse) { if (cell.can && !cell.on) card.hold(cell.row, this, mouse) }
                    onPositionChanged: function(mouse) { if (pressed) dragger.follow(this, mouse) }
                    onReleased: if (!dragger.drop() && containsMouse) card.act(cell.row)
                    onCanceled: dragger.cancel()
                }
                FToolTip { objectName: "accelStepTip"; visible: text !== "" && over.containsMouse && !host.rolled && !win.dialogShown; text: !cell.can ? host.whyNot(cell.row) : host.stepWords ? "" : t("{a} steps", "{a} 步", {a: cell.row.steps}) }
            }
        }
    }
    FText {
        id: ending
        objectName: "accelRowEnd"
        // Where the words do not fit beside the steps or the whole name a tick says that it is chosen, or a warning that it cannot be used; what else does not fit is read under the pointer.
        readonly property real room: card.width - card.endAt - 14 - (take.visible ? 26 : 0)
        readonly property bool tick: (card.inUse || card.lit) && !card.placed && !card.busy && (implicitWidth > room || !card.steps && name.x + name.implicitWidth + 8 + implicitWidth > room)
        anchors.right: parent.right; anchors.rightMargin: 14 + (take.visible ? 26 : 0); anchors.verticalCenter: parent.verticalCenter; visible: text !== ""; opacity: tick ? 0 : 1
        width: tick ? 18 : Math.min(implicitWidth, card.steps ? room : Math.min(room, card.width * .62)); horizontalAlignment: Text.AlignRight
        text: card.state1; wrapMode: Text.NoWrap; elide: Text.ElideRight; lineHeight: 1; font.pixelSize: 13; font.weight: card.lit ? Font.DemiBold : Font.Normal; color: card.ink1
    }
    AccelGlyph { objectName: "accelRowTick"; visible: ending.tick; anchors.right: ending.right; anchors.verticalCenter: parent.verticalCenter; size: 18; path: card.hitch ? "M12 4 21 20H3zM12 10v4M12 17.2v.1" : "M5 12.5l4.5 4.5L19 7.5"; ink: card.hitch ? theme.warning : card.ink1 }
    FToolTip { visible: hover.containsMouse && !host.rolled && !win.dialogShown && text !== ""; text: [name.truncated ? card.title : "", card.against, ending.visible && (ending.truncated || ending.tick) ? card.state1 : ""].filter(Boolean).join(" · ") }

    activeFocusOnTab: can
    Accessible.role: Accessible.RadioButton; Accessible.name: full; Accessible.checked: on
    Accessible.description: [row.recommended ? t("Recommended", "推荐") : "", against, state1].filter(Boolean).join(", ")
    Accessible.onPressAction: act(row)
    Keys.onSpacePressed: act(row)
    Keys.onReturnPressed: act(row)
    Keys.onDeletePressed: if (off) host.takeOff(worn.key)
    onLitChanged: if (lit) Qt.callLater(host.reveal, card)
    Component.onCompleted: if (lit) Qt.callLater(host.reveal, card)
    function hold(row, area, mouse) { dragger.press(row.id, bare ? title : [row.name, row.steps ? t("{a} steps", "{a} 步", {a: row.steps}) : ""].filter(Boolean).join(" "), false, area, mouse) }
    function act(row) { if (!canBe(row)) return; var worn = wornOf(row); if (isOn(row) && (host.spot || !worn.note)) host.pick(worn.key); else host.putOn(row.id) }       // chosen for both, one that has only one of them takes the other too
    Button {
        id: take
        visible: card.off || card.gone; objectName: "accelCross_" + card.row.id; width: 28; height: 28; padding: 0; hoverEnabled: true
        anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
        background: Rectangle { radius: 14; color: take.hovered ? host.tone.takeOver : host.tone.take; border.width: take.visualFocus ? 2 : 0; border.color: theme.accentHover }
        contentItem: Item { AccelGlyph { anchors.centerIn: parent; size: 14; path: "M7 7l10 10M17 7 7 17"; ink: take.hovered ? "white" : host.tone.soft } }
        Accessible.name: card.gone ? t("Remove {piece} from the list", "从列表移除 {piece}", {piece: card.title}) : t("Take off {piece}", "去掉 {piece}", {piece: card.title})
        onClicked: card.gone ? accel.dropAdded(card.row.id) : card.host.takeOff(card.worn.key)
        FToolTip { visible: take.hovered; text: card.gone ? t("Remove from the list", "从列表移除") : t("Take off", "去掉") }
    }
}
