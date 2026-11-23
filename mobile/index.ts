import { registerGlobals } from '@livekit/react-native';
import { registerRootComponent } from 'expo';

import App from './App';

// WebRTC globals for livekit-client; also manages the iOS audio session during calls.
registerGlobals();

registerRootComponent(App);
