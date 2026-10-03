// The library: every game, recently played first, then dev carts, Add a
// game, Controllers and Settings, five to a row. The focused tile grows,
// with a glow that moves to it in 150 ms; the grid scrolls a row at a time
// to keep it in view. Which tile has focus, and the first row in view, are
// the backend's (libFocus, libRow), so both come back after a restart.
import QtQuick

Fader {
    id: lib

    readonly property real u: root.u
    readonly property int cols: 5
    readonly property real margin: 120 * u
    readonly property real tile: 260 * u
    readonly property real gapX: (width - 2 * margin - cols * tile) / (cols - 1)
    readonly property real rowH: tile + 92 * u
    readonly property real headroom: 64 * u  // room above the first row for the glow
    readonly property real focusScale: 1.08
    readonly property real glowPad: 52 * u
    readonly property int index: backend.libFocus
    readonly property bool animate: active && root.live
    readonly property int firstRow: backend.libRow

    function colOf(i) { return i % cols }
    function rowOf(i) { return Math.floor(i / cols) }

    Text {
        x: lib.margin
        y: 48 * lib.u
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
        text: backend.header.status || ""
        color: backend.header.connected ? root.cDim : root.cBad
        font.family: root.sans
        font.pixelSize: 30 * lib.u
    }
    Text {
        x: lib.margin
        y: 132 * lib.u
        visible: backend.header.empty === true
        text: "No games yet. Choose Add a game to add one by its address."
        color: root.cDim
        font.family: root.sans
        font.pixelSize: 30 * lib.u
    }

    Item {
        id: viewport
        y: 160 * lib.u
        width: parent.width
        height: lib.headroom + 2 * lib.rowH + 44 * lib.u  // two rows, and the top of a third
        clip: true

        // Scrolled down, the titles of the row above would show in the
        // glow's headroom: they fade into the background.
        Rectangle {
            z: 1
            visible: lib.firstRow > 0
            width: parent.width
            height: lib.headroom
            gradient: Gradient {
                GradientStop { position: 0.0; color: "#191c28" }
                GradientStop { position: 0.7; color: "#191c28" }
                GradientStop { position: 1.0; color: "#00191c28" }
            }
        }
        // The third row's top fades out: there's more below.
        Rectangle {
            z: 1
            anchors.bottom: parent.bottom
            width: parent.width
            height: 60 * lib.u
            gradient: Gradient {
                GradientStop { position: 0.0; color: "#0012141c" }
                GradientStop { position: 1.0; color: root.cBg }
            }
        }

        Item {
            id: sheet
            width: parent.width
            height: (lib.rowOf(Math.max(0, grid.count - 1)) + 1) * lib.rowH
            y: lib.headroom - lib.firstRow * lib.rowH
            Behavior on y {
                enabled: lib.animate
                NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("scroll", running) }
            }

            BorderImage {
                id: glow
                source: "glow.png"
                border { left: 64; top: 64; right: 64; bottom: 64 }
                visible: grid.count > 0
                width: lib.tile * lib.focusScale + 2 * lib.glowPad
                height: width
                x: lib.margin + lib.colOf(lib.index) * (lib.tile + lib.gapX) + lib.tile / 2 - width / 2
                y: lib.rowOf(lib.index) * lib.rowH + lib.tile / 2 - height / 2
                Behavior on x {
                    enabled: lib.animate
                    NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
                }
                Behavior on y {
                    enabled: lib.animate
                    NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
                }
            }

            Repeater {
                id: grid
                model: backend.tiles

                delegate: Item {
                    id: t
                    required property int index
                    required property string kind
                    required property string name
                    required property string status
                    required property string tone
                    required property real progress
                    required property var cover
                    readonly property bool focused: index === lib.index
                    readonly property bool art: kind === "game" || kind === "cart"

                    x: lib.margin + lib.colOf(index) * (lib.tile + lib.gapX)
                    y: lib.rowOf(index) * lib.rowH
                    width: lib.tile
                    height: lib.rowH
                    // A model reset can destroy a tile mid-animation.
                    Component.onDestruction: if (scaleAnim.running) backend.anim("focus", false)

                    Item {
                        width: lib.tile
                        height: lib.tile
                        scale: t.focused ? lib.focusScale : 1.0
                        Behavior on scale {
                            enabled: lib.animate
                            NumberAnimation { id: scaleAnim; duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
                        }

                        Cover {
                            anchors.fill: parent
                            visible: t.art
                            spec: t.cover
                        }

                        Rectangle {
                            anchors.fill: parent
                            visible: !t.art
                            radius: 18 * lib.u
                            color: root.cPanel
                            border.color: root.cPanelHi
                            border.width: 3 * lib.u
                            Text {
                                anchors.centerIn: parent
                                visible: t.kind === "add"
                                text: "+"
                                color: root.cFg
                                font.family: root.sans
                                font.pixelSize: 140 * lib.u
                            }
                            PadIcon {
                                anchors.centerIn: parent
                                visible: t.kind === "controllers"
                                width: 150 * lib.u
                            }
                            GearIcon {
                                anchors.centerIn: parent
                                visible: t.kind === "settings"
                                width: 140 * lib.u
                            }
                        }

                        // Focus: a white ring, on top of the glow.
                        Rectangle {
                            anchors.fill: parent
                            anchors.margins: -6 * lib.u
                            radius: t.art ? 6 * lib.u : 22 * lib.u
                            color: "transparent"
                            border.color: "white"
                            border.width: 5 * lib.u
                            visible: t.focused
                        }

                        Rectangle {
                            visible: t.status !== ""
                            x: 12 * lib.u
                            y: parent.height - height - (bar.visible ? 34 : 12) * lib.u
                            width: Math.min(parent.width - 24 * lib.u, badge.implicitWidth + 22 * lib.u)
                            height: badge.implicitHeight + 10 * lib.u
                            radius: 10 * lib.u
                            color: "#e012141c"
                            Text {
                                id: badge
                                anchors.centerIn: parent
                                width: Math.min(implicitWidth, parent.parent.width - 46 * lib.u)
                                elide: Text.ElideRight
                                text: t.status
                                color: root.tone(t.tone)
                                font.family: root.sans
                                font.pixelSize: 21 * lib.u
                                font.bold: true
                            }
                        }

                        ProgressBar {
                            id: bar
                            visible: t.progress > -2
                            x: 12 * lib.u
                            width: parent.width - 24 * lib.u
                            y: parent.height - 24 * lib.u
                            height: 12 * lib.u
                            value: t.progress
                            live: lib.animate
                        }
                    }

                    Text {
                        y: lib.tile + 22 * lib.u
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

    // Who's playing: couchmix-input's pads, by player number. They share the
    // room left of the hints equally, and what doesn't fit in a share is
    // cut short (the Controllers screen has room for all of it).
    Row {
        id: players
        objectName: "players"
        x: lib.margin
        y: parent.height - 76 * lib.u
        height: 40 * lib.u
        spacing: 40 * lib.u
        readonly property int n: Math.max(1, backend.players.length)
        readonly property real share: (lib.width - 2 * lib.margin - 320 * lib.u - (n - 1) * spacing) / n
        Repeater {
            model: backend.players
            delegate: Row {
                id: who
                required property var modelData
                spacing: 12 * lib.u
                anchors.verticalCenter: parent.verticalCenter
                Glyph {
                    id: glyph
                    anchors.verticalCenter: parent.verticalCenter
                    label: "P" + who.modelData.slot
                    fill: who.modelData.silent ? root.cBad : root.cAccent
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, players.share - glyph.width - who.spacing)
                    elide: Text.ElideRight
                    text: who.modelData.name
                          + (who.modelData.battery ? " · " + who.modelData.battery : "")
                          + (who.modelData.silent ? " · not responding" : "")
                    color: who.modelData.silent ? root.cBad : root.cDim
                    font.family: root.sans
                    font.pixelSize: 28 * lib.u
                }
            }
        }
    }
}
