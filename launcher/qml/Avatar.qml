import QtQuick

Item {
    id: badge
    property string art
    height: width

    // Leave about 6% of the disc diameter clear beyond each standalone
    // illustration’s furthest tip. Portraits bleed through the lower rim.
    readonly property real artScale: ({
        Whale: 0.72, Octopus: 0.78, Turtle: 0.73, Shark: 0.70,
        Butterfly: 0.74, Dinosaur: 0.72, Ghost: 0.81, Invader: 0.83,
        Rocket: 0.72, Saturn: 0.84, Comet: 0.75, Satellite: 0.87,
        Joystick: 0.83, Dice: 0.84, Gem: 0.86, Crown: 0.82
    })[art] || 1.10

    Canvas {
        objectName: "avatarArt"
        anchors.centerIn: parent
        width: Math.min(parent.width, parent.height)
        height: width
        antialiasing: true
        readonly property url texture: badge.art ? Qt.resolvedUrl("../assets/avatars/" + badge.art.toLowerCase() + ".png") : ""
        property url loadedTexture

        onTextureChanged: {
            if (loadedTexture.toString()) unloadImage(loadedTexture)
            loadedTexture = texture
            if (texture.toString()) loadImage(texture)
            requestPaint()
        }
        onImageLoaded: requestPaint()
        onWidthChanged: requestPaint()

        onPaint: {
            const ctx = getContext("2d")
            ctx.reset()
            if (width <= 0) return
            ctx.fillStyle = "#e8d8bb"
            ctx.fillRect(0, 0, width, height)
            if (texture.toString() && isImageLoaded(texture)) {
                const side = width * badge.artScale
                const inset = (width - side) / 2
                ctx.drawImage(texture, inset, inset, side, side)
            }

            // Trim both the paper and the portrait to a single antialiased edge.
            ctx.beginPath()
            ctx.rect(-2, -2, width + 4, height + 4)
            ctx.moveTo(width, height / 2)
            ctx.arc(width / 2, height / 2, width / 2, 0, Math.PI * 2)
            ctx.fillRule = Qt.OddEvenFill
            ctx.globalCompositeOperation = "destination-out"
            ctx.fillStyle = "black"
            ctx.fill()
        }
    }
}
