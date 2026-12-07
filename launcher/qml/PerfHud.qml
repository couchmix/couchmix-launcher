import QtQuick
import org.kde.layershell 1.0 as Shell

Window {
    id: hud
    readonly property real u: Math.max(0.75, Screen.height / 1080)
    flags: Qt.FramelessWindowHint | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
    Shell.Window.scope: "couchmix-performance"
    Shell.Window.layer: Shell.Window.LayerOverlay
    Shell.Window.anchors: Shell.Window.AnchorTop | Shell.Window.AnchorLeft
    Shell.Window.margins.top: Math.round(24 * u)
    Shell.Window.margins.left: Math.round(24 * u)
    Shell.Window.exclusionZone: -1
    Shell.Window.keyboardInteractivity: Shell.Window.KeyboardInteractivityNone
    width: Math.ceil(label.implicitWidth + 32 * u)
    height: Math.ceil(label.implicitHeight + 16 * u)
    color: "transparent"
    visible: true

    Rectangle {
        anchors.fill: parent
        radius: 12 * hud.u
        color: "#dc222837"
        border.color: "#66798597"
        Text {
            id: label
            anchors.centerIn: parent
            text: readings.text
            textFormat: Text.PlainText
            font.family: "DejaVu Sans"
            font.pixelSize: Math.round(21 * hud.u)
            font.weight: Font.DemiBold
            color: "#f6f8fa"
        }
    }
}
