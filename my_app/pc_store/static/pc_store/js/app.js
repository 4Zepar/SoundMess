import { Actions } from './actions.js';
import { AmbientTree } from './ambient.js';
import { Navigation } from './navigation.js';
import { InfiniteLists } from './infinite-lists.js';
import { Player } from './player.js';

const player = new Player();
const ambient = new AmbientTree();
const lists = new InfiniteLists(player);
let actions;
const navigation = new Navigation({
    lists,
    mount: () => {
        actions.mount();
        ambient.sync();
    },
    unmount: () => actions.unmount(),
    mountDialog: () => ambient.sync(),
});
actions = new Actions(player, navigation);
actions.mount();
lists.mount();

function stopPinch(event) {
    if (matchMedia('(pointer: coarse)').matches && (event.type.startsWith('gesture') || event.touches.length > 1)) {
        event.preventDefault();
    }
}

for (const event of ['touchmove', 'gesturestart', 'gesturechange']) {
    document.addEventListener(event, stopPinch, { passive: false });
}
