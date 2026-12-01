"use strict";
const form = document.querySelector("#auth-form");

// 按用户原始输入提交注册或登录，成功后进入聊天页面。
async function submitCredentials(event) {
  event.preventDefault();
  const button = form.querySelector("button");
  const error = document.querySelector("#auth-error");
  button.disabled = true;
  error.textContent = "";
  const body = JSON.stringify(Object.fromEntries(new FormData(form)));
  try {
    const routes = form.dataset.register === "true" ? ["register", "login"] : ["login"];
    for (const route of routes) {
      const result = await fetch("/api/auth/" + route, {method: "POST", headers: {"Content-Type": "application/json"}, body});
      if (!result.ok) {
        const problem = await result.json();
        throw new Error(typeof problem.detail === "string" ? problem.detail : "请填写账号和密码");
      }
    }
    location.assign("/chat");
  } catch (problem) {
    error.textContent = problem.message;
  } finally {
    button.disabled = false;
  }
}
form.addEventListener("submit", submitCredentials);
