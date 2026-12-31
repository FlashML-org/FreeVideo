import QtQuick
import QtQuick.Layouts

// What the imported offline packages hold, and which of them are not whole.
ColumnLayout {
    spacing: 6; visible: !!s.offline.imported || broken.count > 0
    FText {
        objectName: "importedPackages"; visible: !!s.offline.imported; color: theme.success; font.pixelSize: theme.micro; wrapMode: Text.WordWrap; Layout.fillWidth: true
        text: "✓  " + t("Imported: {names}", "已导入：{names}", {names: s.offline.imported || ""})
    }
    Repeater {
        id: broken; model: s.offline.incomplete || []
        FText {
            required property string modelData; required property int index
            objectName: "incompletePackage-" + index; color: theme.warning; font.pixelSize: theme.micro; wrapMode: Text.WordWrap; Layout.fillWidth: true
            text: t("The {name} package was not imported completely. Import it again.", "{name}没有导完整，请再导入一次", {name: modelData})
        }
    }
}
