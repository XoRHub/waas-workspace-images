// Theme toggle shared by index.html and api.html (theme.js already applied a stored choice before first paint).
(function(){
  'use strict';
  var root=document.documentElement,b=document.getElementById('theme');
  function dark(){return root.dataset.theme?root.dataset.theme==='dark':matchMedia('(prefers-color-scheme: dark)').matches}
  function sync(){b.setAttribute('aria-pressed',String(dark()))}
  b.addEventListener('click',function(){
    root.dataset.theme=dark()?'light':'dark';sync();
    try{localStorage.setItem('theme',root.dataset.theme)}catch(e){}});
  sync();
})();
