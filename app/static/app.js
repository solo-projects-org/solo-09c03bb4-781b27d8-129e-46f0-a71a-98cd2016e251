// 仅做文件名回显等渐进增强；没有 JS 时表单原生提交依然完整可用。
(function () {
  "use strict";
  document.querySelectorAll('input[type="file"]').forEach(function (input) {
    var label = document.querySelector('.filename[data-for="' + input.id + '"]');
    input.addEventListener("change", function () {
      if (!label) return;
      label.textContent = input.files && input.files[0]
        ? input.files[0].name
        : "未选择文件";
    });
  });
})();
