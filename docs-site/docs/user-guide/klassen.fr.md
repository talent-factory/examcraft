# Classes et étudiants

!!! note "Note sur les niveaux"
    Les classes, la statistique d'évolution des étudiants et les évaluations croisées entre examens sont des fonctionnalités Enterprise. Cependant, dans tous les niveaux, les étudiants sont créés automatiquement lors de l'import des résultats ou ajoutés à la main, et peuvent être consultés.

Avec les classes, vous regroupez les étudiants et obtenez une vue d'ensemble transversale de leur évolution de performances. Routes : `/auswertungen/klassen`, `/auswertungen/klassen/:classId`, `/auswertungen/studierende`, `/auswertungen/studierende/:studentId`.

![Classes — Vue d'ensemble](../screenshots/klassen/klassen-liste.png)

## Créer une classe

1. Naviguez vers **Évaluations → Classes**
2. Cliquez sur **Créer une classe**
3. Attribuez un nom (p. ex. « Informatique B 2026 »)
4. Optionnel : saisir une description et l'année scolaire
5. **Enregistrer** — la classe est maintenant vide

## Affecter des étudiants

Sélectionnez la classe dans la liste et cliquez sur **Affecter des étudiants**. Dans la boîte de dialogue, vous pouvez ajouter des étudiants individuels par recherche ou reprendre tous les candidats d'un examen importé.

!!! tip "Affectation automatique lors de l'import de fichier"
    Si l'export JSON de Moodle contient un champ `klasse` ou `class` pour les étudiants, ceux-ci sont automatiquement affectés à la classe correspondante — sans étape manuelle. Les classes qui n'existent pas encore sont également créées automatiquement.

## Détail de la classe et évolution

![Classes — Détail avec graphiques d'évolution](../screenshots/klassen/klassen-detail.png)

Dans le détail de la classe, vous voyez pour tous les examens passés jusqu'à présent :

| Vue | Contenu |
|-----|---------|
| Graphique d'évolution | Valeur moyenne par examen de façon chronologique |
| Liste des examens | Tous les examens avec date, moyenne et taux de réussite |
| Liste des membres | Tous les étudiants avec leur dernier résultat |

## Vue d'ensemble des étudiants

![Étudiants — Liste des données de base](../screenshots/klassen/studierende-liste.png)

Naviguez vers **Évaluations → Étudiants** pour une vue d'ensemble institutionnelle de tous les candidats avec nom, e-mail, classe(s) et date du dernier examen.

### Ajouter un·e étudiant·e à la main

Avec **Ajouter un·e étudiant·e**, vous créez une personne sans import de résultats. Le même formulaire est proposé dans le dialogue de création d'une évaluation de portfolio lorsque la recherche ne trouve personne ; la nouvelle personne est ensuite sélectionnée. L'autorisation de gérer les évaluations de portfolio y suffit.

- **Identifiant externe** (obligatoire) : exactement la valeur fournie par l'import des résultats, soit l'adresse e-mail pour l'import de fichier ou l'ID utilisateur Moodle pour la connexion directe à Moodle. Les majuscules et minuscules comptent. Si la valeur correspond, un import ultérieur utilise l'entrée existante ; sinon, il en crée une deuxième.
- **Nom** (facultatif) : s'il manque, un import ultérieur le complète, à condition de fournir un nom.

Chaque identifiant n'est possible qu'une seule fois par institution.

### Corriger ou supprimer un·e étudiant·e

Les icônes **Modifier** et **Supprimer** de la liste permettent de modifier ou de retirer une personne. L'autorisation `students:manage` est nécessaire.

- **Corriger l'identifiant ou le nom :** les résultats, les classes et les évaluations de portfolio restent liés à la personne. L'import des résultats et le renvoi des notes vers Moodle retrouvent la personne grâce à l'identifiant ; indiquez donc exactement la valeur fournie par votre import (voir « Identifiant externe » ci-dessus). Les anciens noms restent enregistrés avec la personne, sans être affichés ; ExamCraft peut ainsi continuer à les retirer des réponses et des documents de portfolio avant leur envoi à l'IA.
- **Saisi par erreur :** si l'ancienne indication était fausse, par exemple le nom d'une autre personne, cochez cette case lors de la correction. Elle n'est alors pas conservée comme ancien nom. Cela vaut pour tout ce que vous modifiez dans cette étape. Ne cochez pas la case si la personne portait ce nom auparavant.
- **Supprimer un ancien nom :** saisissez le nom complet ou l'adresse e-mail. ExamCraft indique pour quelles personnes cette indication est conservée comme ancienne, et vous la supprimez individuellement. Une partie du nom ne donne aucun résultat. Le nom, l'identifiant et les résultats de la personne restent inchangés.
- **Supprimer :** c'est possible uniquement tant que la personne n'a ni résultat d'examen ni évaluation de portfolio ; sinon, le message en indique le nombre. Les affectations aux classes sont également supprimées. La suppression est irréversible.
- **Supprimer avec toutes les données sur demande :** si une personne demande l'effacement de ses données, choisissez **Supprimer avec toutes les données** après ce message. La boîte de dialogue indique ce qui sera supprimé. Vous confirmez qu'aucune obligation de conservation ne s'y oppose ou que les notes sont archivées hors d'ExamCraft, puis vous saisissez l'identifiant. Si votre connexion remonte à plus de 10 minutes, vous vous reconnectez d'abord.

!!! warning "Avant une suppression sur demande"
    Exportez les notes à conserver et répondez d'abord à une éventuelle demande d'accès. Les moyennes et statistiques des examens passés changeront. Supprimez aussi la personne dans Moodle : une nouvelle importation du même fichier la recrée avec ses résultats. Les fichiers exportés et les notes transmises à Moodle subsistent, et les sauvegardes de la base de données et des fichiers contiennent les données jusqu'à leur expiration. Les journaux d'importation peuvent les contenir jusqu'à 90 jours, les fournisseurs d'IA selon leurs propres délais.

Dans un établissement personnel, cette fonction se trouve dans le menu sous **Effacer des étudiants**, avec **Supprimer un ancien nom**.

Pendant un import qui utilise la personne, la suppression et la modification de l'identifiant ne sont possibles qu'une fois l'import terminé. Si l'import est en train d'ajouter un nom manquant, cela vaut aussi pour la modification du nom.

## Détail d'un étudiant

![Étudiants — Détail d'évolution](../screenshots/klassen/studierende-detail.png)

Le détail d'un étudiant montre :

- **Toutes les soumissions** chronologiquement avec le score obtenu et la note
- **Graphique d'évolution** sur tous les examens
- **Mix de taxonomie de Bloom** des questions traitées (si des tags ont été attribués)
- **Carte thermique des forces/faiblesses** par domaine thématique (si des tags ont été attribués)

## Prochaines étapes

- [:octicons-arrow-right-24: Intégration Moodle](moodle-integration.md)
- [:octicons-arrow-right-24: Évaluations](auswertungen.md)
- [:octicons-arrow-right-24: Statistiques](statistik.md)
- [:octicons-arrow-right-24: Quotas d'abonnement](subscription.md)
