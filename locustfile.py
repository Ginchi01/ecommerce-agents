# -*- coding: utf-8 -*-
"""电商三 Agent 工作台压测脚本。

跑法（工程根目录）：
    locust -f locustfile.py --headless -u 20 -r 5 -t 60s --host http://127.0.0.1:8002

参数：-u 并发用户数，-r 每秒启动数，-t 持续时间。
场景：规则层订单查询（快路径）与政策 RAG 路径各占一定权重；
     指标在 Locust 控制台 / 结束汇总里看 P50/P95/P99 与 RPS。
"""
from locust import HttpUser, task, between


class AgentUser(HttpUser):
    wait_time = between(0.5, 1.5)

    def on_start(self):
        # 登录拿 token
        r = self.client.post("/api/v1/login", json={"username": "buyer"})
        self.token = r.json()["token"]
        self.h = {"Authorization": f"Bearer {self.token}"}
        # 每个虚拟用户建自己的会话，避免串号
        c = self.client.post("/api/v1/conversations",
                             json={"account_id": 1, "agent_type": "cs"},
                             headers=self.h)
        self.cid = str(c.json().get("conversation_id"))

    @task(3)
    def ask_order(self):
        """规则层快路径：查我的订单。"""
        self.client.post("/api/v1/messages",
                         json={"conversation_id": self.cid, "content": "我的订单有哪些"},
                         headers=self.h, name="/messages [规则层·订单]")

    @task(1)
    def ask_policy(self):
        """政策 RAG 路径：售后政策咨询。"""
        self.client.post("/api/v1/messages",
                         json={"conversation_id": self.cid, "content": "退货运费谁承担"},
                         headers=self.h, name="/messages [政策·RAG]")
