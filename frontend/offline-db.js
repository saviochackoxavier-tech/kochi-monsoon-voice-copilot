/* IndexedDB cache shared by the page and the service worker. */
(function (global) {
  "use strict";

  var NAME = "kochi-offline";
  var VERSION = 1;
  var STORES = ["snapshots", "matrices", "tiles"];
  var memory = {};

  function open() {
    return new Promise(function (resolve) {
      if (!global.indexedDB) {
        resolve(null);
        return;
      }
      var request = global.indexedDB.open(NAME, VERSION);
      request.onupgradeneeded = function () {
        var db = request.result;
        STORES.forEach(function (store) {
          if (!db.objectStoreNames.contains(store)) {
            db.createObjectStore(store, { keyPath: "id" });
          }
        });
      };
      request.onsuccess = function () {
        resolve(request.result);
      };
      request.onerror = function () {
        resolve(null);
      };
    });
  }

  function withStore(store, mode, action) {
    return open().then(function (db) {
      if (!db) {
        memory[store] = memory[store] || {};
        return action(null);
      }
      return new Promise(function (resolve) {
        var transaction = db.transaction(store, mode);
        var request = action(transaction.objectStore(store));
        transaction.oncomplete = function () {
          resolve(request ? request.result : undefined);
        };
        transaction.onerror = function () {
          resolve(undefined);
        };
      });
    });
  }

  function put(store, record) {
    return withStore(store, "readwrite", function (objectStore) {
      if (!objectStore) {
        memory[store][record.id] = record;
        return null;
      }
      return objectStore.put(record);
    });
  }

  function get(store, id) {
    return withStore(store, "readonly", function (objectStore) {
      if (!objectStore) {
        return { result: memory[store] ? memory[store][id] : undefined };
      }
      return objectStore.get(id);
    }).then(function (record) {
      return record || null;
    });
  }

  function storeSnapshot(payload) {
    var snapshot = Object.assign({}, payload, { _syncedAt: Date.now() });
    return Promise.all([
      put("snapshots", { id: "latest", snapshot: snapshot }),
      put("tiles", {
        id: "kochi-vector",
        generated_at: snapshot.generated_at,
        nodes: snapshot.graph ? snapshot.graph.nodes : [],
        edges: snapshot.graph ? snapshot.graph.edges : [],
        thresholds: snapshot.thresholds,
      }),
    ]).then(function () {
      return snapshot;
    });
  }

  function readSnapshot() {
    return get("snapshots", "latest").then(function (row) {
      return row && row.snapshot ? row.snapshot : null;
    });
  }

  function matrixKey(origin, destination, snapshotAt) {
    return (
      String(origin).toLowerCase() +
      "|" +
      String(destination).toLowerCase() +
      "|" +
      snapshotAt
    );
  }

  function putMatrix(origin, destination, snapshotAt, matrix) {
    return put("matrices", {
      id: matrixKey(origin, destination, snapshotAt),
      origin: origin,
      destination: destination,
      snapshot_at: snapshotAt,
      matrix: matrix,
    });
  }

  function getMatrix(origin, destination, snapshotAt) {
    return get("matrices", matrixKey(origin, destination, snapshotAt)).then(function (row) {
      return row && row.matrix ? row.matrix : null;
    });
  }

  global.KochiDB = {
    NAME: NAME,
    VERSION: VERSION,
    put: put,
    get: get,
    storeSnapshot: storeSnapshot,
    readSnapshot: readSnapshot,
    putMatrix: putMatrix,
    getMatrix: getMatrix,
    matrixKey: matrixKey,
  };
})(self);
