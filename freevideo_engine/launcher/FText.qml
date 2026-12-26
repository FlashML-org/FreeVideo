import QtQuick

Text {
    color: theme.text
    font.family: backend.fontFamily      // the interface language's font order (Traditional Chinese has its own)
    font.pixelSize: theme.body
    // Cut in the middle works on one line only: a line that wrapped at a space would end there, and the rest be missing.
    wrapMode: elide === Text.ElideMiddle ? Text.NoWrap : Text.Wrap
    lineHeight: 1.2
    textFormat: Text.PlainText
}
