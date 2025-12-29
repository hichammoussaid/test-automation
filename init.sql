-- 1. Enregistrement des Objets (Sélecteurs)
INSERT INTO selectors (id, description) VALUES 
('btn_login_home', 'Bouton Log In de la barre de navigation'),
('input_email', 'Champ de saisie de l''email'),
('input_password', 'Champ de saisie du mot de passe'),
('btn_submit', 'Bouton de validation du formulaire');

-- 2. Définition des variantes (Self-healing)
INSERT INTO selector_variants (selector_id, xpath_value, priority) VALUES 
('btn_login_home', '//a[contains(@href, "/login")]', 1),
('btn_login_home', 'text="Log In"', 2),
('input_email', '//input[@name="email"]', 1),
('input_password', '//input[@name="password"]', 1),
('btn_submit', '//button[@type="submit"]', 1);

-- 3. Création des Étapes (Nœuds)
INSERT INTO nodes (id, name, description) VALUES 
(1, 'Home_Page', 'Page d''accueil de Hugging Face'),
(2, 'Login_Page', 'Page de saisie des identifiants');

-- 4. Définition des Actions par Nœud
-- Sur la Home Page : On clique sur Login
INSERT INTO node_actions (node_id, selector_id, action_type, step_order) 
VALUES (1, 'btn_login_home', 'click', 1);

-- Sur la Login Page : On saisit les credentials
INSERT INTO node_actions (node_id, selector_id, action_type, action_value, step_order) VALUES 
(2, 'input_email', 'fill', 'ton_email@exemple.com', 1),
(2, 'input_password', 'fill', 'ton_mot_de_passe_secret', 2),
(2, 'btn_submit', 'click', NULL, 3);

-- 5. Définition de la Transition (Le chemin)
INSERT INTO transitions (from_node_id, to_node_id) 
VALUES (1, 2);

-- 6. Création du Scénario final
INSERT INTO scenarios (name, description, domaine_fonctionnel, type_test, start_node_id) 
VALUES ('Connexion HuggingFace', 'Test de flux de connexion standard', 'Auth', 'SMOKE', 1);