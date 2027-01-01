import { Actions } from './actions.js?v=mobile-playback';
import { AmbientTree } from './ambient.js?v=radio-pixels';
import { Navigation } from './navigation.js?v=page-shell';
import { InfiniteLists } from './infinite-lists.js?v=radio-library';
import { Player, formatTime } from './player.js?v=mobile-playback';
import { mountControls } from './form-controls.js?v=library-sections';
import { installSelectMenu } from './select-menu.js';
import { mountArtistStrip } from './artist-strip.js';

const player = new Player();
const ambient = new AmbientTree();
const enhance = root => {
    mountControls(root, formatTime);
    root.querySelectorAll('.artist-portrait img').forEach(img => {
        if (img.ownerDocument === document && img.currentSrc && img.complete && !img.naturalWidth) img.hidden = true;
    });
};
document.addEventListener('error', event => {
    if (event.target.matches?.('.artist-portrait img')) event.target.hidden = true;
}, true);
const lists = new InfiniteLists(player, enhance);
installSelectMenu();
let actions;
let unmountArtistStrip;
const mountPage = () => {
    const shell = document.getElementById('app-shell');
    enhance(shell);
    unmountArtistStrip = mountArtistStrip(shell);
    actions.mount();
};
const navigation = new Navigation({
    lists,
    mount: () => {
        mountPage();
        ambient.sync();
    },
    unmount: () => {
        unmountArtistStrip?.();
        actions.unmount();
    },
    mountDialog: () => {
        enhance(document.getElementById('page-dialog'));
        ambient.sync();
    },
});
actions = new Actions(player, navigation);
mountPage();
lists.mount();

if (window.isSecureContext && 'serviceWorker' in navigator) {
    const worker = document.querySelector('script[data-worker]')?.dataset.worker;
    if (worker) {
        navigator.serviceWorker.register(worker, { updateViaCache: 'none' }).catch(error => {
            console.warn('SoundMess service worker', error);
        });
    }
}
