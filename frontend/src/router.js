import { createRouter, createWebHistory } from 'vue-router'
import Search from './views/SearchView.vue'
import History from './views/HistoryView.vue'
import Document from './views/DocumentView.vue'
import Admin from './views/Admin.vue'
import Auth from './views/AuthView.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: (to) => '/search' + to.fullPath.slice(1) },
    { path: '/search', name: 'search', component: Search },
    { path: '/history', name: 'history', component: History },
    { path: '/documents/:id', name: 'document', component: Document },
    { path: '/login', name: 'login', component: Auth },
    { path: '/setup', name: 'setup', component: Auth },
    { path: '/admin/kbs/:id?', component: Admin, meta: { admin: true } },
    { path: '/admin/users/:id?', component: Admin, meta: { admin: true } },
    {
      path: '/admin/settings/:section?',
      component: Admin,
      meta: { admin: true },
    },
    { path: '/admin/monitoring', component: Admin, meta: { admin: true } },
    { path: '/admin/audit', component: Admin, meta: { admin: true } },
    { path: '/admin/logs', redirect: '/admin/audit' },
    ...['/kbs/:id?', '/users/:id?', '/settings/:section?', '/monitoring'].map(
      (path) => ({
        path,
        redirect: (to) => ({
          path: '/admin' + to.path,
          query: to.query,
          hash: to.hash,
        }),
      }),
    ),
    { path: '/admin/errors', component: Admin, meta: { admin: true } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
