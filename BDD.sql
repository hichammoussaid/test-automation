-- 1. Catalogue des Scénarios
CREATE TABLE scenarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    description TEXT,
    domaine_fonctionnel TEXT, -- ex: 'Paiement', 'Auth'
    type_test TEXT CHECK(type_test IN ('NR', 'NEW_FEATURE', 'SMOKE')),
    ordre_execution INTEGER DEFAULT 0,
    start_node_id INTEGER,
    FOREIGN KEY (start_node_id) REFERENCES nodes(id)
);

-- 2. Dictionnaire des Objets (Sélecteurs)
CREATE TABLE selectors (
    id TEXT PRIMARY KEY, -- ex: 'btn_valider'
    description TEXT
);

-- 3. Variantes des Sélecteurs (Synonymes)
CREATE TABLE selector_variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    selector_id TEXT,
    xpath_value TEXT NOT NULL, -- ex: '//button[text()="Valider"]'
    priority INTEGER DEFAULT 1,
    FOREIGN KEY (selector_id) REFERENCES selectors(id)
);

-- 4. Structure du Graphe (Étapes)
CREATE TABLE nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE,
    description TEXT
);

CREATE TABLE node_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id INTEGER,
    selector_id TEXT,
    action_type TEXT, -- 'click', 'fill', 'wait'
    action_value TEXT, -- Valeur à saisir
    step_order INTEGER,
    FOREIGN KEY (node_id) REFERENCES nodes(id),
    FOREIGN KEY (selector_id) REFERENCES selectors(id)
);

CREATE TABLE transitions (
    from_node_id INTEGER,
    to_node_id INTEGER,
    PRIMARY KEY (from_node_id, to_node_id),
    FOREIGN KEY (from_node_id) REFERENCES nodes(id),
    FOREIGN KEY (to_node_id) REFERENCES nodes(id)
);

-- 5. Reporting
CREATE TABLE test_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario_id INTEGER,
    start_time DATETIME DEFAULT CURRENT_TIMESTAMP,
    end_time DATETIME,
    status TEXT, -- 'PASSED', 'FAILED'
    error_message TEXT,
    FOREIGN KEY (scenario_id) REFERENCES scenarios(id)
);

CREATE TABLE test_steps_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    node_name TEXT,
    action_info TEXT,
    status TEXT,
    duration_ms INTEGER,
    screenshot_path TEXT,
    FOREIGN KEY (run_id) REFERENCES test_runs(id)
);

CREATE TABLE IF NOT EXISTS selector_success_rate (
    variant_id INTEGER PRIMARY KEY,
    success_count INTEGER DEFAULT 0,
    failure_count INTEGER DEFAULT 0,
    last_used DATETIME,
    FOREIGN KEY (variant_id) REFERENCES selector_variants(id)
);

-- Mettre à jour test_steps_log
ALTER TABLE test_steps_log ADD COLUMN log_level TEXT DEFAULT 'INFO';
ALTER TABLE test_steps_log ADD COLUMN error_message TEXT;
ALTER TABLE test_steps_log ADD COLUMN timestamp DATETIME DEFAULT CURRENT_TIMESTAMP;