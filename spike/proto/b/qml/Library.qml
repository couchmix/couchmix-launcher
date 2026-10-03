// The library: five columns of covers, the focused one scaled up with a
// glow that moves to it in 150 ms. The grid scrolls a row at a time.
import QtQuick

Item {
    id: lib
    property bool active
    property int index: 0
    property int firstRow: 0

    readonly property real u: root.u
    readonly property int cols: 5
    readonly property real margin: 120 * u
    readonly property real tile: 300 * u
    readonly property real gapX: (width - 2 * margin - cols * tile) / (cols - 1)
    readonly property real rowH: tile + 104 * u
    readonly property real focusScale: 1.08
    readonly property real glowPad: 56 * u
    readonly property int easing: Easing.OutCubic

    opacity: active ? 1 : 0
    visible: opacity > 0
    Behavior on opacity {
        NumberAnimation { duration: 180; easing.type: lib.easing; onRunningChanged: backend.anim("screen", running) }
    }

    function colOf(i) { return i % cols }
    function rowOf(i) { return Math.floor(i / cols) }

    function press(a) {
        var n = grid.count
        if (n === 0)
            return
        var i = index
        if (a === "left")
            i = Math.max(0, i - 1)
        else if (a === "right")
            i = Math.min(n - 1, i + 1)
        else if (a === "up")
            i = i >= cols ? i - cols : i
        else if (a === "down")
            i = rowOf(i) < rowOf(n - 1) ? Math.min(n - 1, i + cols) : i
        else if (a === "confirm") {
            var t = grid.itemAt(index)
            if (t && t.kind === "add")
                root.setScreen("keyboard")
            else
                backend.openTile(index)
            return
        }
        if (i !== index) {
            var from = index
            index = i
            backend.focusMoved("library", from, i)
        }
    }

    onIndexChanged: {
        var r = rowOf(index)
        if (r < firstRow)
            firstRow = r
        else if (r > firstRow + 1)
            firstRow = r - 1
    }

    Text {
        x: lib.margin
        y: 50 * lib.u
        text: "Couchmix"
        color: root.cFg
        font.family: root.sans
        font.pixelSize: 56 * lib.u
        font.bold: true
    }
    Text {
        anchors.right: parent.right
        anchors.rightMargin: lib.margin
        y: 66 * lib.u
        text: (backend.connected ? "" : "Console not connected  ·  ") + backend.padsText
        color: root.cDim
        font.family: root.sans
        font.pixelSize: 30 * lib.u
    }

    Item {
        id: viewport
        y: 120 * lib.u
        width: parent.width
        height: parent.height - y
        clip: true

        Item {
            id: sheet
            width: parent.width
            height: (lib.rowOf(Math.max(0, grid.count - 1)) + 1) * lib.rowH
            y: 70 * lib.u - lib.firstRow * lib.rowH
            Behavior on y {
                NumberAnimation { duration: 150; easing.type: lib.easing; onRunningChanged: backend.anim("scroll", running) }
            }

            BorderImage {
                id: glow
                source: "../assets/glow.png"
                border { left: 64; top: 64; right: 64; bottom: 64 }
                visible: grid.count > 0
                width: lib.tile * lib.focusScale + 2 * lib.glowPad
                height: width
                x: lib.margin + lib.colOf(lib.index) * (lib.tile + lib.gapX) + lib.tile / 2 - width / 2
                y: lib.rowOf(lib.index) * lib.rowH + lib.tile / 2 - height / 2
                Behavior on x {
                    NumberAnimation { duration: 150; easing.type: lib.easing; onRunningChanged: backend.anim("focus", running) }
                }
                Behavior on y {
                    NumberAnimation { duration: 150; easing.type: lib.easing; onRunningChanged: backend.anim("focus", running) }
                }
                // Part of the attract loop: the glow breathes.
                SequentialAnimation on opacity {
                    loops: Animation.Infinite
                    running: true
                    paused: !(lib.active && root.look === "content" && !root.frozen)
                    NumberAnimation { from: 1.0; to: 0.6; duration: 1400; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.6; to: 1.0; duration: 1400; easing.type: Easing.InOutSine }
                }
            }

            Repeater {
                id: grid
                model: backend.tilesModel
                onCountChanged: lib.index = Math.max(0, Math.min(lib.index, count - 1))

                delegate: Item {
                    id: t
                    required property int index
                    required property string kind
                    required property string name
                    required property string cover
                    required property string status
                    required property string tone
                    readonly property bool focused: index === lib.index

                    x: lib.margin + lib.colOf(index) * (lib.tile + lib.gapX)
                    y: lib.rowOf(index) * lib.rowH
                    width: lib.tile
                    height: lib.rowH
                    // A model reset can destroy a tile mid-animation.
                    Component.onDestruction: if (scaleAnim.running) backend.anim("focus", false)

                    Item {
                        id: art
                        width: lib.tile
                        height: lib.tile
                        scale: t.focused ? lib.focusScale : 1.0
                        Behavior on scale {
                            NumberAnimation { id: scaleAnim; duration: 150; easing.type: lib.easing; onRunningChanged: backend.anim("focus", running) }
                        }

                        Image {
                            anchors.fill: parent
                            visible: t.kind !== "add"
                            source: t.cover
                            sourceSize.width: 512
                            sourceSize.height: 512
                            mipmap: true
                            smooth: true
                            // Decoded before the frame that shows them, so
                            // the first library frame has its covers.
                            asynchronous: false
                        }
                        Rectangle {
                            anchors.fill: parent
                            visible: t.kind === "add"
                            radius: 16 * lib.u
                            color: root.cPanel
                            border.color: root.cPanelHi
                            border.width: 3 * lib.u
                            Text {
                                anchors.centerIn: parent
                                text: "+"
                                color: root.cFg
                                font.family: root.sans
                                font.pixelSize: 140 * lib.u
                            }
                        }
                        Rectangle {
                            anchors.fill: parent
                            anchors.margins: -5 * lib.u
                            radius: 21 * lib.u
                            color: "transparent"
                            border.color: "white"
                            border.width: 4 * lib.u
                            opacity: t.focused ? 1 : 0
                            Behavior on opacity {
                                NumberAnimation { duration: 150; easing.type: lib.easing }
                            }
                        }
                        Rectangle {
                            visible: t.status !== ""
                            x: 14 * lib.u
                            y: parent.height - height - 14 * lib.u
                            width: badge.implicitWidth + 24 * lib.u
                            height: badge.implicitHeight + 12 * lib.u
                            radius: 10 * lib.u
                            color: "#d812141c"
                            Text {
                                id: badge
                                anchors.centerIn: parent
                                text: t.status
                                color: root.tone(t.tone)
                                font.family: root.sans
                                font.pixelSize: 24 * lib.u
                            }
                        }
                    }

                    Text {
                        y: lib.tile + 26 * lib.u
                        width: lib.tile
                        horizontalAlignment: Text.AlignHCenter
                        elide: Text.ElideRight
                        text: t.name
                        color: t.focused ? root.cFg : root.cDim
                        font.family: root.sans
                        font.pixelSize: 30 * lib.u
                        font.bold: t.focused
                    }
                }
            }
        }
    }
}
