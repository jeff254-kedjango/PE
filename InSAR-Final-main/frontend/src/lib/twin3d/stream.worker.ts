/** The worker that runs the building-tile stream beside the view's thread (streamProtocol.ts says why). */
import { serveStream, type WorkerScope } from "./streamProtocol";

serveStream(self as unknown as WorkerScope);
