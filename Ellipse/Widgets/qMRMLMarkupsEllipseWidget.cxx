/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "qMRMLMarkupsEllipseWidget.h"
#include "ui_qMRMLMarkupsEllipseWidget.h"

// MRML Nodes includes
#include "vtkMRMLMarkupsEllipseNode.h"

// VTK includes
#include <vtkMath.h>
#include <vtkWeakPointer.h>

// --------------------------------------------------------------------------
class qMRMLMarkupsEllipseWidgetPrivate : public Ui_qMRMLMarkupsEllipseWidget
{
  Q_DECLARE_PUBLIC(qMRMLMarkupsEllipseWidget);

protected:
  qMRMLMarkupsEllipseWidget* const q_ptr;

public:
  qMRMLMarkupsEllipseWidgetPrivate(qMRMLMarkupsEllipseWidget* object);
  void setupUi(qMRMLMarkupsEllipseWidget*);

  vtkWeakPointer<vtkMRMLMarkupsEllipseNode> MarkupsEllipseNode;
};

// --------------------------------------------------------------------------
qMRMLMarkupsEllipseWidgetPrivate::qMRMLMarkupsEllipseWidgetPrivate(qMRMLMarkupsEllipseWidget* object)
  : q_ptr(object)
{
}

// --------------------------------------------------------------------------
void qMRMLMarkupsEllipseWidgetPrivate::setupUi(qMRMLMarkupsEllipseWidget* widget)
{
  Q_Q(qMRMLMarkupsEllipseWidget);

  this->Ui_qMRMLMarkupsEllipseWidget::setupUi(widget);
  this->ellipseCollapsibleButton->setVisible(false);
}

// --------------------------------------------------------------------------
qMRMLMarkupsEllipseWidget::qMRMLMarkupsEllipseWidget(QWidget* parent)
  : Superclass(parent)
  , d_ptr(new qMRMLMarkupsEllipseWidgetPrivate(this))
{
  this->setup();
}

// --------------------------------------------------------------------------
qMRMLMarkupsEllipseWidget::~qMRMLMarkupsEllipseWidget() = default;

// --------------------------------------------------------------------------
void qMRMLMarkupsEllipseWidget::setup()
{
  Q_D(qMRMLMarkupsEllipseWidget);
  d->setupUi(this);
}
// --------------------------------------------------------------------------
void qMRMLMarkupsEllipseWidget::updateWidgetFromMRML()
{
  Q_D(qMRMLMarkupsEllipseWidget);

  if (!this->canManageMRMLMarkupsNode(d->MarkupsEllipseNode))
  {
    d->ellipseCollapsibleButton->setVisible(false);
    return;
  }

  d->ellipseCollapsibleButton->setVisible(true);

  if (d->MarkupsEllipseNode->GetNumberOfControlPoints() < 3)
  {
    d->axis1ValueLabel->setText("-");
    d->axis2ValueLabel->setText("-");
    return;
  }

  double v1[3] = { 0.0 };
  double v2[3] = { 0.0 };
  d->MarkupsEllipseNode->GetAxis1VectorWorld(v1);
  d->MarkupsEllipseNode->GetAxis2VectorWorld(v2);
  d->axis1ValueLabel->setText(QString::number(vtkMath::Norm(v1), 'f', 2));
  d->axis2ValueLabel->setText(QString::number(vtkMath::Norm(v2), 'f', 2));
}

//-----------------------------------------------------------------------------
bool qMRMLMarkupsEllipseWidget::canManageMRMLMarkupsNode(vtkMRMLMarkupsNode* markupsNode) const
{
  Q_D(const qMRMLMarkupsEllipseWidget);

  vtkMRMLMarkupsEllipseNode* ellipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(markupsNode);
  if (!ellipseNode)
  {
    return false;
  }

  return true;
}

// --------------------------------------------------------------------------
void qMRMLMarkupsEllipseWidget::setMRMLMarkupsNode(vtkMRMLMarkupsNode* markupsNode)
{
  Q_D(qMRMLMarkupsEllipseWidget);

  d->MarkupsEllipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(markupsNode);
  this->setEnabled(markupsNode != nullptr);
}
