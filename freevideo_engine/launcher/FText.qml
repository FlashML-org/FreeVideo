import QtQuick

Text {
    color: theme.text
    font.family: backend.fontFamily      // the interface language's font order (Traditional Chinese has its own)
    font.pixelSize: theme.body
    // Cut in the middle works on one line only: a line that wrapped at a space would end there, and the rest be missing.
    wrapMode: elide === Text.ElideMiddle ? Text.NoWrap : Text.Wrap
    lineHeight: 1.2
    // What a line has over the height of its letters is put under them. Half of it goes above, so that the words stand in the middle of
    // their own height, beside an icon and in a coloured ground alike; the height stays as it is. Text that is centred in a height has it
    // so already. Reckoned from the size, not from the laid out line, which would ask for itself: a line is 1.32 to 1.45 sizes high.
    readonly property real lift: verticalAlignment === Text.AlignTop ? font.pixelSize * 1.4 * (lineHeight - 1) / 2 : 0
    topPadding: lift; bottomPadding: -lift
    textFormat: Text.PlainText
}
