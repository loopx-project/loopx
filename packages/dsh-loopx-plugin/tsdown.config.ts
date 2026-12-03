import { defineConfig } from 'tsdown'

export default defineConfig({
  name: 'dsh-loopx-plugin/host',
  entry: {
    index: 'build-temp/host/packages/dsh-loopx-plugin/src/index.js',
    'init-command': 'build-temp/host/packages/dsh-loopx-plugin/src/init-command.js',
    driver: 'build-temp/host/packages/dsh-loopx-plugin/src/driver.js',
    observer: 'build-temp/host/packages/dsh-loopx-plugin/src/observer.js',
    'native-operation-context': 'build-temp/host/packages/dsh-loopx-plugin/src/native-operation-context.js',
    'native-operation': 'build-temp/host/packages/dsh-loopx-plugin/src/native-operation.js',
  },
  outDir: 'lib',
  format: ['esm'],
  platform: 'node',
  target: 'es2024',
  fixedExtension: false,
  dts: false,
  clean: false,
  sourcemap: false,
})
