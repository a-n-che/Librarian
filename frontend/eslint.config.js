import vue from 'eslint-plugin-vue'

export default [
  ...vue.configs['flat/essential'],
  {
    files: ['**/*.{js,vue}'],
    rules: { 'vue/multi-word-component-names': 'off' },
  },
]
