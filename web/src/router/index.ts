import { createRouter, createWebHistory } from "vue-router";

import ConversationView from "@/views/ConversationView.vue";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/c/:conversationId", name: "conversation", component: ConversationView },
    { path: "/", redirect: () => ({ name: "conversation", params: { conversationId: "new" } }) },
  ],
});
