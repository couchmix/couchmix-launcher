'use strict'

const { app, BrowserWindow } = require('electron')
const assert = require('node:assert/strict')
const path = require('node:path')
const startPads = require('./pads.cjs')

function fail(error) {
  console.error(error)
  app.exit(1)
}

setTimeout(() => fail('Timed out waiting for virtual pad'), 10000)
app.whenReady().then(async () => {
  const window = new BrowserWindow({
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true, nodeIntegration: false, sandbox: true,
    },
  })
  const page = window.webContents
  page.on('preload-error', (e, file, error) => fail(error))
  const stop = startPads(page, fail)
  const html = `<script>
    window.connected = new Promise(resolve => addEventListener('gamepadconnected', resolve))
    window.disconnected = new Promise(resolve => addEventListener('gamepaddisconnected', resolve))
  </script>`
  const url = 'data:text/html,' + encodeURIComponent(html)
  for (let i = 0; i < 2; ++i) {
    // On the second load the helper is idle. Only the cached snapshot can
    // deliver the state to the newly created renderer.
    await page.loadURL(url)
    assert.deepEqual(await page.executeJavaScript(`connected.then(event => {
      const pads = navigator.getGamepads(), p = pads[3]
      return [
        typeof process, typeof require, event instanceof GamepadEvent, p instanceof Gamepad,
        event.gamepad === p, p.index, p.mapping, p.connected, pads.slice(0,3),
        p.axes.slice(0,2), p.buttons.flatMap((b,i) => b.pressed ? [i] : [])
      ]
    })`), ['undefined', 'undefined', true, true, true, 3, 'standard', true,
      [null, null, null], [-1, 1], [0, 6, 9, 12]])
  }
  // The fixture disconnects only when SDL receives both expected motor values.
  assert.deepEqual(await page.executeJavaScript(`(async () => {
    const actuator = navigator.getGamepads()[3].vibrationActuator
    const waiting = actuator.playEffect('dual-rumble', {duration: 500, startDelay: 300})
    const reset = await actuator.reset()
    const playing = actuator.playEffect('dual-rumble', {
      duration: 4000, strongMagnitude: 1, weakMagnitude: 0.5
    })
    const {gamepad} = await disconnected
    return [await waiting, reset, await playing, gamepad.connected, navigator.getGamepads()[3]]
  })()`), ['preempted', 'complete', 'preempted', false, null])
  stop()
  console.log('PASS SDL2 → isolated preload → Gamepad → rumble → SDL2')
  app.quit()
}).catch(fail)
