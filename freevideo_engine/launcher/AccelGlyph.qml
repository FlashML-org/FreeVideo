import QtQuick
import QtQuick.Shapes

// One line drawing on a 24 by 24 ground, in the weight the page's other signs have.
Item {
    id: glyph
    property string path: ""
    property color ink: theme.muted
    property real size: 18
    implicitWidth: size; implicitHeight: size; width: size; height: size
    // The words it stands beside. Their box says little of where the letters are in it, so the middle of what is drawn is asked for: large
    // and without hinting, or it would come in whole pixels. `line` is the place of this sign from the top of the words, on their first line,
    // in whole dots of the screen: between two of them it would be blurred.
    property Item beside: null
    readonly property real line: beside ? Math.round((beside.baselineOffset + (letters.tightBoundingRect.y + letters.tightBoundingRect.height / 2) / 16 - size / 2) * Screen.devicePixelRatio) / Screen.devicePixelRatio : 0
    TextMetrics {
        id: letters
        text: glyph.beside ? glyph.beside.text : ""; font.hintingPreference: Font.PreferNoHinting; font.pixelSize: (glyph.beside ? glyph.beside.font.pixelSize : 1) * 16
        font.family: glyph.beside ? glyph.beside.font.family : ""; font.weight: glyph.beside ? glyph.beside.font.weight : Font.Normal
    }
    // Where Qt draws without a graphics card, a shape in a list goes on past the list's edge. A painted one ends there.
    readonly property bool painted: GraphicsInfo.api === GraphicsInfo.Software
    onPathChanged: drawn.requestPaint()
    onInkChanged: drawn.requestPaint()
    Shape {
        visible: !glyph.painted
        width: glyph.size; height: glyph.size       // a shape's own size is its line's: a dash would be as low as it is thin
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeColor: glyph.ink; strokeWidth: 1.8; fillColor: "transparent"; capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
            scale: Qt.size(glyph.size / 24, glyph.size / 24)
            PathSvg { path: glyph.path }
        }
    }
    Canvas {
        id: drawn
        visible: glyph.painted
        width: glyph.size; height: glyph.size
        onWidthChanged: requestPaint()
        onPaint: {
            var ctx = getContext("2d")
            ctx.reset(); ctx.scale(width / 24, height / 24)
            ctx.strokeStyle = glyph.ink; ctx.lineWidth = 1.8 * 24 / width; ctx.lineCap = "round"; ctx.lineJoin = "round"
            ctx.path = glyph.path; ctx.stroke()
        }
    }
}
