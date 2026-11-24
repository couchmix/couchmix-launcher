// Curated GOG.com native recipes: "From GOG.com — Ready to play" grid + inline QR linking.
import QtQuick

Fader {
    id: gog
    readonly property real u: root.u
    readonly property var info: backend.gog || ({})
    readonly property var auth: info.auth || ({})
    readonly property string authState: auth.state || "idle"
    readonly property bool authActive: authState === "starting" || authState === "pending" || authState === "error"
    readonly property var games: info.games || []
    readonly property int sel: info.focus || 0
    readonly property int firstRow: info.row || 0
    readonly property int cols: info.cols || 5
    readonly property var focusedGame: (games.length > 0 && sel >= 0 && sel < games.length) ? games[sel] : null
    readonly property real edge: surface.contentInset
    readonly property real gap: 40 * u
    readonly property real gridTop: status.y + (status.height > 0 ? status.height + 20 * u : 0)
    readonly property real tile: Math.min((width - 2 * edge - (cols - 1) * gap) / cols,
                                          (height - 120 * u - surface.padding - gridTop - gap) / 2)
    readonly property real columnPitch: cols > 1 ? (width - 2 * edge - tile) / (cols - 1) : 0
    readonly property real pitch: tile + gap

    WidePane {
        id: surface
        contentBottom: authPane.visible ? authPane.y + authPane.height
                       : gridView.visible ? gog.gridTop + gridView.restingHeight
                       : status.y + status.height
    }

    PaneHeading {
        pane: surface
        text: "From GOG.com — Ready to play"
    }

    Row {
        x: gog.edge
        y: 224 * gog.u
        spacing: 16 * gog.u

        Rectangle {
            height: 44 * gog.u
            width: acctLabel.implicitWidth + 32 * gog.u
            radius: 22 * gog.u
            color: gog.info.linked === true ? Theme.focusTint : Theme.raised
            Text {
                id: acctLabel
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: gog.info.linked === true
                      ? ("Connected" + ((gog.info.username || "") !== "" ? (" · " + gog.info.username) : ""))
                      : "Not connected — Press Y to link GOG.com"
                color: gog.info.linked === true ? Theme.focusText : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * gog.u
            }
        }
    }

    // Inline QR auth panel when connecting GOG.com
    Item {
        id: authPane
        objectName: "gogAuthPane"
        visible: gog.authActive
        x: gog.edge
        y: 296 * gog.u
        width: gog.width - 2 * gog.edge
        height: 440 * gog.u

        QrCode {
            id: gogQr
            objectName: "gogAuthQr"
            x: 0
            y: 0
            width: 400 * gog.u
            height: 400 * gog.u
            qrData: gog.auth.qr || ({})
        }

        Rectangle {
            visible: !gogQr.visible
            x: gogQr.x
            y: gogQr.y
            width: gogQr.width
            height: gogQr.height
            radius: 18 * gog.u
            color: Theme.raised
            Text {
                anchors.centerIn: parent
                width: parent.width - 40 * gog.u
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: gog.authState === "starting" ? "Starting GOG.com sign-in..."
                      : (gog.auth.detail || "Sign-in unavailable.")
                color: gog.authState === "error" ? Theme.coral : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * gog.u
            }
        }

        Column {
            x: 450 * gog.u
            y: 24 * gog.u
            width: authPane.width - x
            spacing: 20 * gog.u

            Text {
                width: parent.width
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: gog.authState === "pending"
                      ? "Scan the QR code with your phone to connect your GOG.com library."
                      : gog.authState === "error"
                        ? (gog.auth.detail || "GOG.com sign-in failed. Press A to try again.")
                        : "Contacting GOG.com..."
                color: gog.authState === "error" ? Theme.coral : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * gog.u
            }

            Text {
                visible: (gog.auth.user_code || "") !== ""
                textFormat: Text.PlainText
                text: "Code: " + (gog.auth.user_code || "")
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 42 * gog.u
            }

            Text {
                visible: (gog.auth.url || "") !== ""
                width: parent.width
                wrapMode: Text.WrapAnywhere
                maximumLineCount: 2
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: gog.auth.url || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 24 * gog.u
            }
        }
    }

    Column {
        id: status
        visible: !gog.authActive
        x: gog.edge
        y: 292 * gog.u
        width: gog.width - 2 * x
        spacing: 14 * gog.u

        Row {
            visible: !gog.info.loading && gog.focusedGame !== null
            spacing: 16 * gog.u
            Text {
                width: Math.min(implicitWidth, status.width - 360 * gog.u)
                textFormat: Text.PlainText
                text: gog.focusedGame
                      ? (gog.focusedGame.name
                         + (gog.focusedGame.creator ? (" · " + gog.focusedGame.creator) : ""))
                      : ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 26 * gog.u
                elide: Text.ElideRight
            }
            Rectangle {
                visible: gog.focusedGame !== null && (gog.focusedGame.recipe_label || "") !== ""
                height: 36 * gog.u
                width: recipeText.implicitWidth + 24 * gog.u
                radius: 18 * gog.u
                color: Theme.raised
                Text {
                    id: recipeText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: gog.focusedGame ? (gog.focusedGame.recipe_label || "") : ""
                    color: gog.focusedGame && gog.focusedGame.recipe_kind === "portmaster_bridge"
                           ? Theme.accent : Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 22 * gog.u
                }
            }
        }

        Text {
            visible: gog.info.loading === true
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: "Loading GOG.com curated recipes..."
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 34 * gog.u
        }

        Text {
            visible: !gog.info.loading && (gog.info.error || "") !== ""
            anchors.horizontalCenter: parent.horizontalCenter
            width: gog.width - 2 * gog.edge
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: gog.info.error || ""
            color: Theme.coral
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * gog.u
        }

        Column {
            visible: !gog.info.loading && (gog.info.error || "") === ""
                     && gog.games.length === 0 && gog.info.linked !== true
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 18 * gog.u
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                textFormat: Text.PlainText
                text: "Connect your GOG.com account to install native ScummVM, DOS, and PortMaster classics."
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * gog.u
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                textFormat: Text.PlainText
                text: "Press A to connect GOG.com with a QR code."
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 30 * gog.u
            }
        }

        Text {
            visible: !gog.info.loading && (gog.info.error || "") === ""
                     && gog.games.length === 0 && gog.info.linked === true
            anchors.horizontalCenter: parent.horizontalCenter
            textFormat: Text.PlainText
            text: "No supported GOG.com native recipes found in your library yet."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * gog.u
        }
    }

    Item {
        id: gridView
        visible: !gog.authActive && !gog.info.loading && gog.games.length > 0
        x: 0
        y: gog.gridTop - 20 * gog.u
        width: gog.width
        readonly property int rows: Math.min(2, Math.ceil(gog.games.length / gog.cols) - gog.firstRow)
        readonly property real restingHeight: Math.max(0, rows * gog.pitch - gog.gap)
        height: restingHeight + 40 * gog.u
        clip: true

        Item {
            y: 20 * gog.u - gog.firstRow * gog.pitch
            width: parent.width

            Repeater {
                model: gog.games
                delegate: Tile {
                    required property int index
                    required property var modelData
                    readonly property int r: Math.floor(index / gog.cols)
                    readonly property int c: index % gog.cols
                    readonly property bool focused: index === gog.sel

                    objectName: "gogTile"
                    kind: "game"
                    name: modelData.name || ""
                    badge: modelData.badge || ""
                    brief: modelData.badge || ""
                    tone: modelData.tone || "muted"
                    cover: modelData.cover || ({})
                    compact: true
                    target: focused ? gog.tile + 18 * gog.u : gog.tile
                    side: gog.tile + 18 * gog.u
                    x: gog.edge + c * gog.columnPitch - (size - gog.tile) / 2
                    y: r * gog.pitch - (size - gog.tile) / 2
                    ring: focused && !root.modalOpen
                    visible: r >= gog.firstRow && r <= gog.firstRow + 2
                }
            }
        }
    }
}
