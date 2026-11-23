// Who's playing? (milestone 017): with two or more profiles, at boot and
// when the screen wakes from off. The title as the pairing screen's (64 px,
// centred), then every profile's avatar in a row across the middle, its
// name under it. The one playing last has the focus: the outlined artwork
// grows like a focused tile, so one A carries on.
import QtQuick

Fader {
    id: who

    readonly property real u: root.u
    readonly property var info: backend.whos
    readonly property var people: info.profiles || []
    readonly property int sel: info.focus || 0
    readonly property bool animate: active && root.live
    readonly property real rowGap: 64 * u
    readonly property real gap: 40 * u
    // Up to five at full size; eight fit the 1680 px between the margins.
    readonly property real cell: Math.min(232 * u, (1680 * u - (people.length - 1) * gap) / Math.max(1, people.length))
    readonly property real side: Math.min(176 * u, cell - 40 * u)

    RoomGlass {
        anchors.horizontalCenter: parent.horizontalCenter
        y: heading.y - padding
        width: Math.max(heading.width, players.width) + 2 * padding
        height: players.y + players.height + padding - y
    }

    Text {
        id: heading
        objectName: "whosTitle"
        anchors.horizontalCenter: parent.horizontalCenter
        y: (who.height - height - who.rowGap - players.height) / 2
        textFormat: Text.PlainText
        text: who.info.title || ""
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 64 * who.u
        font.letterSpacing: -0.64 * who.u
    }

    Row {
        id: players
        objectName: "whosRow"
        anchors.horizontalCenter: parent.horizontalCenter
        y: heading.y + heading.height + who.rowGap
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
                height: name.y + name.height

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

                    Avatar {
                        anchors.fill: parent
                        highlighted: person.focused
                        art: person.modelData.art || ""

                    }
                }
                Component.onDestruction: if (grow.running) backend.anim("focus", false)
                Text {
                    id: name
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
