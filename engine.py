import sqlite3
import asyncio
import time
from playwright.async_api import async_playwright


# Utiliser des timeouts différents selon l'action
TIMEOUTS = {
    'navigation': 10000,
    'interaction': 5000,
    'verification': 2000
}

class GraphTestEngine:
    def __init__(self, db_path):
        self.db_path = db_path

    def _get_db(self):
        return sqlite3.connect(self.db_path)

    # Séparer les sélecteurs par type dès le début
    def _parse_selector(self, variant: str) -> str:
        """Normalise les variantes de sélecteurs"""
        v = variant.strip()
        if v.startswith("/") or v.startswith("(/"):
            return f"xpath={v}"
        elif "=" in v and any(v.startswith(p) for p in ["css=", "text=", "id="]):
            return v
        else:
            return f"css={v}"  # Défaut CSS plus robuste que text
        
    async def get_smart_locator(self, page, selector_id, conn):
        cursor = conn.cursor()
        cursor.execute("SELECT xpath_value FROM selector_variants WHERE selector_id = ?", (selector_id,))
        raw_variants = [row[0].strip() for row in cursor.fetchall()]
        # On teste chaque variante l'une après l'autre (Séquentiel)
        for v in raw_variants:
            current_selector = self._parse_selector(v)
            # 2. Tenter de localiser l'élément
            try:
                print(f"DEBUG: Essai de la variante : {current_selector}")
                locator = page.locator(current_selector).first
            
                # On vérifie si l'élément est réellement présent et visible avec un timeout court
                # pour ne pas ralentir le script si une variante échoue
                await locator.wait_for(state="attached", timeout=2000)
            
                print(f"✅ Variante fonctionnelle trouvée : {current_selector}")
                return locator            
            except Exception:
                # Si ça échoue, on passe simplement à la variante suivante
                print(f"⚠️ Variante échouée : {current_selector}")
                continue            
        # Si on arrive ici, aucune variante n'a fonctionné
        raise Exception(f"Aucun sélecteur valide trouvé pour : {selector_id}")

    async def run_scenario(self, scenario_name):
        conn = self._get_db()
        print(f"conn {conn}")
        cursor = conn.cursor()

        # 1. Charger le scénario
        cursor.execute("SELECT id, start_node_id FROM scenarios WHERE name = ?", (scenario_name,))
        sc_res = cursor.fetchone()
        if not sc_res: return print(f"Scénario {scenario_name} introuvable.")
        scenario_id, current_node_id = sc_res

        # 2. Initialiser le Run
        cursor.execute("INSERT INTO test_runs (scenario_id, status) VALUES (?, 'RUNNING')", (scenario_id,))
        run_id = cursor.lastrowid
        conn.commit()

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=False)
            page = await browser.new_page()
            
            try:
                await page.goto("https://huggingface.co") # URL de base par défaut
                
                while current_node_id:
                    # Charger les infos du nœud
                    cursor.execute("SELECT name FROM nodes WHERE id = ?", (current_node_id,))
                    node_name = cursor.fetchone()[0]

                    # Charger et exécuter les actions
                    cursor.execute("""
                        SELECT selector_id, action_type, action_value 
                        FROM node_actions WHERE node_id = ? ORDER BY step_order""", (current_node_id,))
                    
                    for sel_id, act_type, val in cursor.fetchall():
                        start_time = time.time()
                        locator = await self.get_smart_locator(page, sel_id, conn)
                        
                        try:
                            if act_type == "click":
                                await locator.click(timeout=5000)
                            elif act_type == "fill":
                                await locator.fill(val, timeout=5000)
                            self._log_step(conn, run_id, node_name, f"{act_type} {sel_id}", "OK", start_time)
                        except Exception as e:
                            shot = f"err_{run_id}_{node_name}.png"
                            await page.screenshot(path=shot)
                            self._log_step(conn, run_id, node_name, str(e), "FAILED", start_time, shot)
                            raise e

                    # Trouver le nœud suivant
                    cursor.execute("SELECT to_node_id FROM transitions WHERE from_node_id = ?", (current_node_id,))
                    next_res = cursor.fetchone()
                    current_node_id = next_res[0] if next_res else None

                cursor.execute("UPDATE test_runs SET status='PASSED', end_time=CURRENT_TIMESTAMP WHERE id=?", (run_id,))
                print(f"✅ {scenario_name} réussi !")

            except Exception as e:
                cursor.execute("UPDATE test_runs SET status='FAILED', error_message=?, end_time=CURRENT_TIMESTAMP WHERE id=?", (str(e), run_id))
            
            finally:
                conn.commit()
                conn.close()
                await browser.close()

def _log_step(self, conn, run_id, node, info, status, start_t, shot=None):
    duration = int((time.time() - start_t) * 1000)
    
    # Ajouter le niveau de log
    log_level = "ERROR" if status == "FAILED" else "INFO"
    
    conn.execute("""
        INSERT INTO test_steps_log 
        (run_id, node_name, action_info, status, duration_ms, screenshot_path, log_level, timestamp) 
        VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
    """, (run_id, node, info, status, duration, shot, log_level))
    conn.commit()
    

# --- EXÉCUTION ---
if __name__ == "__main__":
    engine = GraphTestEngine('/Users/hicham/playwright/src/engine.db')
    asyncio.run(engine.run_scenario("Connexion HuggingFace"))