import { createPlaceMapCard } from '/static/space/place-map.js';
window.view = createPlaceMapCard({
  type: 'place_map', title: '公开测试地点', show_home: false,
  places: [{ name: '东京站', lat: 35.681236, lon: 139.767125 }],
});
document.querySelector('#host').append(view.root);
window.view.openExpanded();
