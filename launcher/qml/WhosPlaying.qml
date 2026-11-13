// Who's playing? (milestone 017): with two or more profiles, at boot and
// when the screen wakes from off. The title as the pairing screen's (64 px,
// centred), then every profile's avatar in a row across the middle, its
// name under it. The one playing last has the focus: the accent ring with
// a gap of ground, and the scale a focused tile has, so one A carries on.
import QtQuick

Fader {
    id: who

    readonly property real u: root.u
    readonly property var info: backend.whos
    readonly property var people: info.profiles || []
    readonly property int sel: info.focus || 0
    readonly property bool animate: active && root.live
    readonly property real gap: 40 * u
    // Up to five at full size; eight fit the 1680 px between the margins.
    readonly property real cell: Math.min(232 * u, (1680 * u - (people.length - 1) * gap) / Math.max(1, people.length))
    readonly property real side: Math.min(176 * u, cell - 40 * u)

    Text {
        objectName: "whosTitle"
        anchors.horizontalCenter: parent.horizontalCenter
        y: 228 * who.u
        textFormat: Text.PlainText
        text: who.info.title || ""
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 64 * who.u
        font.letterSpacing: -0.64 * who.u
    }

    Row {
        objectName: "whosRow"
        anchors.horizontalCenter: parent.horizontalCenter
        y: 548 * who.u - who.side / 2 - 40 * who.u
        spacing: who.gap

        Repeater {
            model: who.people
            delegate: Item {
                id: person
                required property int index
                required property var modelData
                readonly property bool focused: index === who.sel
                objectName: "whosProfile"
                width: who.cell
                height: who.side + 120 * who.u

                Item {
                    id: disc
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: who.side
                    height: who.side
                    scale: person.focused ? 1.08 : 1
                    Behavior on scale {
                        enabled: who.animate
                        NumberAnimation { id: grow; duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
                    }
                    Connections {
                        target: who
                        function onAnimateChanged() {
                            if (!who.animate && grow.running)
                                grow.complete()
                        }
                    }

                    // The ring: 6 px of accent, 5 px of ground inside it.
                    Rectangle {
                        visible: person.focused
                        anchors.centerIn: parent
                        width: parent.width + 22 * who.u
                        height: width
                        radius: width / 2
                        color: "transparent"
                        border.width: 6 * who.u
                        border.color: Theme.ring
                    }
                    Avatar {
                        anchors.fill: parent
                        initial: person.modelData.initial || ""
                        fill: person.modelData.fill || Theme.raised2
                        ink: person.modelData.ink || Theme.text
                    }
                }
                Component.onDestruction: if (grow.running) backend.anim("focus", false)
                Text {
                    objectName: "whosName"
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: who.side + 44 * who.u
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: person.modelData.name || ""
                    color: person.focused ? Theme.text : Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 32 * who.u
                }
            }
        }
    }
}
