import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control
    property bool primary: false
    property bool selected: false
    property bool danger: false
    property bool singleLine: false
    // A disabled button that is the only statement of what is happening: full strength, not a call to act.
    property bool waiting: false
    // Looks unavailable but stays clickable, so a click can say why (its hover tip or a line beside it gives the reason).
    property bool unavailable: false
    // A text link: accent text, no frame.
    property bool link: false
    // A secondary key: the dark ground, an accent frame and accent words.
    property bool outline: false
    // A frameless button whose words start at its left edge, in line with a framed button or the words above it. Its
    // width stays the same (the padding moves to the right), and its hover fill and focus frame reach 16 px past the words
    // on both sides, the left side out into the space before the button.
    property bool flushLeft: false
    // The same at the other end: the words of a frameless button end at its right edge, under the framed buttons' right edges.
    property bool flushRight: false
    implicitHeight: Math.max(theme.height, contentItem.implicitHeight + 14)
    // A text the button may change to: its width is the wider of the two, so the row does not move.
    property string widthText: ""
    TextMetrics { id: reserve; font: control.font; text: control.widthText }
    implicitWidth: Math.max(80, Math.max(contentItem.implicitWidth, reserve.advanceWidth) + leftPadding + rightPadding)
    property string glyph: ""
    leftPadding: flushLeft ? 0 : flushRight ? 32 : glyph ? 36 : 16; rightPadding: flushLeft ? 32 : flushRight ? 0 : 16
    leftInset: flushLeft ? -16 : flushRight ? Math.max(0, width - Math.min(contentItem.implicitWidth, availableWidth) - 16) : 0
    rightInset: flushLeft ? Math.max(0, width - Math.min(contentItem.implicitWidth, availableWidth) - 16) : flushRight ? -16 : 0
    topPadding: 7; bottomPadding: 7
    font.pixelSize: theme.body; font.weight: primary ? Font.DemiBold : Font.Medium
    hoverEnabled: true
    opacity: (enabled && !unavailable) || waiting ? 1 : 0.42
    contentItem: Text {
        text: control.text; font: control.font
        color: control.waiting ? theme.text : control.primary ? theme.bg : control.outline ? theme.accent : control.danger ? theme.danger : control.selected ? theme.accent
             : control.link ? (control.hovered ? theme.accentHover : theme.accent)
             : control.flat && !control.hovered ? theme.muted : theme.text
        horizontalAlignment: control.flushLeft ? Text.AlignLeft : control.flushRight ? Text.AlignRight : Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
        wrapMode: control.singleLine ? Text.NoWrap : Text.Wrap
        elide: control.singleLine ? Text.ElideRight : Text.ElideNone
        Behavior on color { ColorAnimation { duration: 110 } }
    }
    background: Rectangle {
        radius: theme.radiusSm
        color: control.waiting ? theme.raised : control.primary ? (control.down ? theme.accentDim : control.hovered ? theme.accentHover : theme.accent) :
               control.outline ? (control.down ? theme.sheen : control.hovered ? theme.accentGlass : theme.accentSubtle) : control.selected ? theme.accentSubtle : control.down ? theme.sheen : control.hovered ? theme.hover :
               control.flat ? "transparent" : theme.raised
        border.width: control.activeFocus && control.visualFocus ? 2 : (control.primary && !control.waiting) || control.flat ? 0 : 1
        border.color: control.activeFocus && control.visualFocus ? theme.accentHover : control.selected || control.outline ? theme.accentDim : theme.border
        Behavior on color { ColorAnimation { duration: 110 } }
    }
    FIcon { visible: !!control.glyph; kind: control.glyph; ink: control.contentItem && control.contentItem.color !== undefined ? control.contentItem.color : theme.text; weight: 2; width: 14; height: 14
            x: 14; anchors.verticalCenter: parent.verticalCenter }
    Accessible.name: text
}
