import { createRouter, createWebHistory } from "vue-router";

import ConversationView from "@/views/ConversationView.vue";
import RouteGraphView from "@/views/RouteGraphView.vue";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/graphs/routes/:artifactId", name: "route-graph", component: RouteGraphView },
    { path: "/c/:conversationId", name: "conversation", component: ConversationView },
    { path: "/", redirect: () => ({ name: "conversation", params: { conversationId: "new" } }) },
  ],
});
