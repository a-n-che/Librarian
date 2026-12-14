import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router.js'
import { i18n } from './i18n.js'
import { pinia } from './api.js'
import './base.css'
import './shell.css'

createApp(App).use(pinia).use(router).use(i18n).mount('#app')
